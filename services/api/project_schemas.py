"""
Pydantic schemas for Clean architecture API

These schemas define the request/response models for the new project-based API
that follows Label Studio patterns while preserving BenGER's LLM features.
"""

from datetime import datetime
from typing import Any, Dict, Generic, List, Literal, Optional, TypeVar, Union

from pydantic import BaseModel, Field, field_validator, model_validator

import generation_fidelity

PublicRole = Literal["ANNOTATOR", "CONTRIBUTOR"]

T = TypeVar("T")


# ============= Prompt Structure Schemas (Issue #762) =============


class PromptStructureBase(BaseModel):
    """Base schema for prompt structure definition

    Validation Rules:
    - name: 1-255 characters, required
    - description: optional text
    - system_prompt: required string or dict template
    - instruction_prompt: required string or dict template
    - evaluation_prompt: optional string or dict template
    - judge_*: optional fields for LLM-as-Judge evaluation
    - Prompts cannot be empty strings
    - Template dicts must be valid JSON objects
    """

    name: str = Field(
        ..., min_length=1, max_length=255, description="Display name for the structure"
    )
    description: Optional[str] = Field(
        None, description="Description of what this structure is used for"
    )
    system_prompt: Union[str, Dict[str, Any]] = Field(
        ..., description="System prompt (string or template)"
    )
    instruction_prompt: Union[str, Dict[str, Any]] = Field(
        ..., description="Instruction prompt (string or template)"
    )
    evaluation_prompt: Optional[Union[str, Dict[str, Any]]] = Field(
        None, description="Optional evaluation prompt"
    )
    # LLM-as-Judge specific fields
    judge_system_prompt: Optional[str] = Field(
        None,
        description="System prompt for LLM judge. Supports {criterion}, {rubric} variables",
    )
    judge_instruction_prompt: Optional[str] = Field(
        None,
        description="Instruction prompt for LLM judge. Supports {prediction}, {ground_truth}, {criterion} variables",
    )
    judge_criteria: Optional[List[str]] = Field(
        None,
        description="List of criteria to evaluate when using this prompt structure",
    )
    exclude_from_generation: bool = Field(
        False,
        description=(
            "When true, generation runs that do not pass explicit "
            "structure_keys (missing-mode sweeps, task-status enumeration) "
            "skip this structure. For prompts that other features reference "
            "by key (e.g. Bewertungsbogen generation) without being general "
            "generation prompts. Explicitly requested structure_keys still "
            "win."
        ),
    )
    # Answer-format options (generation_fidelity). The defaults keep the
    # behaviour of a structure that predates them.
    append_schema_instruction: bool = Field(
        True,
        description=(
            "Append the label config's answer fields as a JSON skeleton to "
            "the user prompt. Off, the user prompt is sent as the structure "
            "renders it."
        ),
    )
    structured_output: Literal["auto", "off"] = Field(
        "auto",
        description=(
            "auto: request provider structured output with a JSON schema "
            "derived from the label config; off: plain text request, the "
            "answer is parsed from free text."
        ),
    )
    format_retry: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "{message}: ask once again in the same conversation when the "
            "answer yields no answer field; the first answer is kept."
        ),
    )
    answer_schema: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "{fields: {control: {key: template, values: {template: stored}}}}: "
            "answer keys and choice values built from task data with "
            "{{path}} placeholders."
        ),
    )
    refusal_heuristic: Optional[Dict[str, Any]] = Field(
        None,
        description=(
            "{pattern, flags?: 'i', window?: 1500}: mark an answer as a "
            "refusal when the pattern matches its opening."
        ),
    )

    @field_validator('format_retry')
    @classmethod
    def validate_format_retry(cls, v):
        return generation_fidelity.validate_format_retry(v)

    @field_validator('answer_schema')
    @classmethod
    def validate_answer_schema(cls, v):
        return generation_fidelity.validate_answer_schema(v)

    @field_validator('refusal_heuristic')
    @classmethod
    def validate_refusal_heuristic(cls, v):
        return generation_fidelity.validate_refusal_heuristic(v)

    @field_validator('system_prompt', 'instruction_prompt', 'evaluation_prompt')
    @classmethod
    def validate_prompt_structure(cls, v, info):
        """Validate that prompt is either string or dict with required fields"""
        if v is None:
            # evaluation_prompt is optional
            if info.field_name == 'evaluation_prompt':
                return v
            raise ValueError(f"{info.field_name} is required")

        if isinstance(v, str):
            # Don't allow empty strings
            if not v.strip():
                raise ValueError(f"{info.field_name} cannot be empty")
            return v

        if isinstance(v, dict):
            # If it's a template dict, validate it has the required fields
            # This is a basic validation - actual template validation happens in parser
            if not v:
                raise ValueError(f"{info.field_name} cannot be an empty dictionary")
            return v

        raise ValueError(f"{info.field_name} must be either a string or a dictionary")


class PromptStructureCreate(PromptStructureBase):
    """Schema for creating a new prompt structure"""


class PromptStructureUpdate(BaseModel):
    """Schema for updating an existing prompt structure"""

    name: Optional[str] = Field(None, min_length=1, max_length=255)
    description: Optional[str] = None
    system_prompt: Optional[Union[str, Dict[str, Any]]] = None
    instruction_prompt: Optional[Union[str, Dict[str, Any]]] = None
    evaluation_prompt: Optional[Union[str, Dict[str, Any]]] = None
    # LLM-as-Judge specific fields
    judge_system_prompt: Optional[str] = None
    judge_instruction_prompt: Optional[str] = None
    judge_criteria: Optional[List[str]] = None
    exclude_from_generation: Optional[bool] = None
    append_schema_instruction: Optional[bool] = None
    structured_output: Optional[Literal["auto", "off"]] = None
    format_retry: Optional[Dict[str, Any]] = None
    answer_schema: Optional[Dict[str, Any]] = None
    refusal_heuristic: Optional[Dict[str, Any]] = None


class PromptStructureResponse(PromptStructureBase):
    """Schema for prompt structure responses"""

    key: str = Field(..., description="Unique key for this structure within the project")
    schema_instruction_preview: Optional[str] = Field(
        None,
        description=(
            "Read-only: the text a generation with this structure appends to "
            "the user prompt (the label config's answer fields), or null when "
            "it appends nothing."
        ),
    )


class GenerationConfigStructures(BaseModel):
    """Schema for generation_config with prompt structures support"""

    selected_configuration: Dict[str, Any] = Field(
        default_factory=dict,
        description="Currently selected configuration with models and active_structures",
    )
    prompt_structures: Dict[str, PromptStructureBase] = Field(
        default_factory=dict, description="Map of structure_key to prompt structure definitions"
    )

    @field_validator('selected_configuration')
    @classmethod
    def validate_selected_config(cls, v):
        """Ensure selected_configuration has required fields"""
        if not v:
            return {"models": [], "active_structures": []}
        if "models" not in v:
            v["models"] = []
        if "active_structures" not in v:
            v["active_structures"] = []
        return v


# Project schemas
#: ``projects.grading_release_mode`` (grading_basis.RELEASE_MODES).
GradingReleaseMode = Literal["immediate", "review"]


class ProjectBase(BaseModel):
    """Base project schema"""

    title: str = Field(..., min_length=1, max_length=255, description="Project title")
    description: Optional[str] = Field(None, description="Project description")
    label_config: Optional[str] = Field(
        None, description="Label Studio XML/JSON config for annotation interface"
    )
    # Note: generation_structure removed in Issue #762 - now in generation_config.prompt_structures
    expert_instruction: Optional[str] = Field(None, description="Instructions for annotators")
    show_instruction: bool = Field(True, description="Show instructions to annotators")
    instructions_always_visible: bool = Field(False, description="Override 'don't show again' and always show instructions")
    show_skip_button: bool = Field(True, description="Allow annotators to skip tasks")
    enable_empty_annotation: bool = Field(True, description="Allow empty annotations")
    show_annotation_history: bool = Field(False, description="Show annotation history")


class ProjectCreate(ProjectBase):
    """Schema for creating a project"""

    # null: not set, the project follows its configs
    # (grading_basis.project_release_mode).
    grading_release_mode: Optional[GradingReleaseMode] = None

    is_private: bool = Field(
        False, description="Whether this is a private project (not assigned to any organization)"
    )
    # The organization a new project belongs to. Absent (and not public):
    # a private project. The caller must hold an active ORG_ADMIN or
    # CONTRIBUTOR membership there (a superadmin may target any org).
    organization_id: Optional[str] = Field(
        None,
        max_length=64,
        description="Organization to create the project in; omitted = private project.",
    )
    is_public: bool = Field(
        False,
        description="Whether this project is public (visible/interactable by all authenticated users across all orgs).",
    )
    public_role: Optional[PublicRole] = Field(
        None,
        description="Role public visitors are treated as for is_public projects. ANNOTATOR (view+annotate) or CONTRIBUTOR (also add tasks, run jobs). Required when is_public=True.",
    )
    # Project kind / origin (extended-edition student experience). Free-form,
    # length-capped nullable strings at CREATION — NOT enums — so the
    # community edition stays forward-compatible. ``kind`` is also editable
    # later via ProjectUpdate (enum-validated there, and update_project
    # rejects changes on origin='student' projects so a student project can
    # never be silently un-flagged back into the public leaderboards).
    # ``origin`` stays write-once.
    kind: Optional[str] = Field(
        None, max_length=32, description='Project kind, e.g. "exam" or "flashcard_collection" (extended).'
    )
    origin: Optional[str] = Field(
        None, max_length=32, description='Project origin, e.g. "student" (extended).'
    )
    # Display icon (an emoji). Editable later via ProjectUpdate.
    icon: Optional[str] = Field(None, max_length=16, description="Project emoji icon.")

    @field_validator("icon")
    @classmethod
    def _icon_is_emoji(cls, v):
        return _validate_icon(v)
    # Timed access window (optional; see ProjectUpdate for semantics).
    window_start_at: Optional[datetime] = None
    window_end_at: Optional[datetime] = None
    # Optional group scope for the org attachment (org-context creations
    # only): the project is then visible inside the org solely to that
    # group's members, the org's ORG_ADMINs, and the creator. Must be an
    # active group of the target org that the creator may scope to.
    organization_group_id: Optional[str] = Field(
        None,
        description="Scope the org attachment to this organization group (NULL = whole org).",
    )

    @model_validator(mode="after")
    def _validate_visibility(self):
        if self.is_private and self.is_public:
            raise ValueError("A project cannot be both private and public")
        if self.is_public and self.public_role == None:  # noqa: E711
            self.public_role = "ANNOTATOR"
        if not self.is_public:
            self.public_role = None
        return self

    @model_validator(mode="after")
    def _validate_window(self):
        if (
            self.window_start_at is not None
            and self.window_end_at is not None
            and self.window_end_at <= self.window_start_at
        ):
            raise ValueError("window_end_at must be after window_start_at")
        return self


def _validate_icon(v):
    """Shared icon guard: an emoji sequence (possibly with ZWJ/variation
    selectors), never plain text/markup — the value renders verbatim in
    lists, headers and the global discover directory."""
    if v is None:
        return v
    v = v.strip()
    if not v:
        return None
    if any(ord(ch) < 0x2000 for ch in v):
        raise ValueError("icon must be an emoji")
    return v


class ProjectUpdate(BaseModel):
    """Schema for updating a project"""

    title: Optional[str] = Field(None, min_length=1, max_length=255)
    description: Optional[str] = None
    icon: Optional[str] = Field(None, max_length=16, description="Project emoji icon.")

    @field_validator("icon")
    @classmethod
    def _icon_is_emoji(cls, v):
        return _validate_icon(v)

    # Project kind — the single source of truth for the extended edition's
    # student-facing discovery/listing (exam / flashcard deck). Unlike the
    # free-form creation field, updates are enum-validated: only the values
    # the student surfaces understand (or an explicit null to clear back to a
    # generic project). update_project additionally rejects kind CHANGES on
    # origin='student' projects (anti-un-flag contract).
    kind: Optional[str] = Field(
        None,
        max_length=32,
        description='Project kind: "exam", "flashcard_collection", or null (generic).',
    )

    @field_validator("kind")
    @classmethod
    def _kind_is_known(cls, v):
        if v is not None and v not in ("exam", "flashcard_collection"):
            raise ValueError('kind must be "exam", "flashcard_collection", or null')
        return v

    label_config: Optional[str] = None
    # Note: generation_structure removed in Issue #762 - now in generation_config.prompt_structures
    expert_instruction: Optional[str] = None
    instructions: Optional[str] = None  # Alias for expert_instruction
    show_instruction: Optional[bool] = None
    instructions_always_visible: Optional[bool] = None
    conditional_instructions: Optional[List[Dict[str, Any]]] = Field(
        None, description="Conditional instruction variants [{id, content, weight}]"
    )
    show_skip_button: Optional[bool] = None
    show_submit_button: Optional[bool] = None  # Frontend field
    require_comment_on_skip: Optional[bool] = None  # Frontend field
    require_confirm_before_submit: Optional[bool] = None  # Frontend field
    skip_queue: Optional[str] = Field(None, pattern="^(requeue_for_me|requeue_for_others|ignore_skipped)$", description="Skip behavior: requeue_for_me, requeue_for_others, ignore_skipped")
    # Post-annotation questionnaire (Issue #1208)
    questionnaire_enabled: Optional[bool] = Field(
        None, description="Show post-annotation questionnaire after submission"
    )
    questionnaire_config: Optional[str] = Field(
        None, description="Label Studio XML config for post-annotation questionnaire"
    )
    enable_empty_annotation: Optional[bool] = None
    show_annotation_history: Optional[bool] = None
    # Note: color and sampling fields removed in migration 95726e4be27e
    maximum_annotations: Optional[int] = None
    min_annotations_per_task: Optional[int] = Field(
        None, ge=1, description="Minimum annotations required per task"
    )
    llm_model_ids: Optional[List[str]] = Field(
        None,
        description="DEPRECATED: Use generation_config instead. List of LLM model IDs for generation",
    )
    generation_config: Optional[Dict[str, Any]] = Field(
        None, description="Generation configuration including model selection"
    )
    evaluation_config: Optional[Dict[str, Any]] = Field(
        None, description="Evaluation configuration with selected methods and parameters"
    )
    is_archived: Optional[bool] = None
    # Extended feature flags
    annotation_time_limit_enabled: Optional[bool] = None
    annotation_time_limit_seconds: Optional[int] = None
    strict_timer_enabled: Optional[bool] = None
    restorable_checkpoints_enabled: Optional[bool] = None
    checkpoint_interval_seconds: Optional[int] = None
    # Timed access window (annotate/generate/evaluate). Both null ⇒ no window.
    # Gates the access group only; anyone who can edit the project is exempt.
    window_start_at: Optional[datetime] = None
    window_end_at: Optional[datetime] = None
    review_enabled: Optional[bool] = None
    review_mode: Optional[str] = None
    allow_self_review: Optional[bool] = None
    korrektur_enabled: Optional[bool] = None
    korrektur_config: Optional[List[Dict[str, Any]]] = None
    immediate_evaluation_enabled: Optional[bool] = None
    # When True, annotators see all task fields (incl. the reference solution)
    # when reviewing their own submitted work in Meine Aufgaben; when False
    # (default) that view is filtered to only the fields they saw while labeling.
    annotator_full_visibility_after_submit: Optional[bool] = None
    # Whether annotators see the per-step detail of their grading after
    # submitting. null = follow annotator_full_visibility_after_submit;
    # an explicit null in a PATCH resets the project to that default.
    annotator_step_detail_after_submit: Optional[bool] = None
    # Whether the automatic gradings of a submitted answer are released at
    # once or wait for a teacher, for every method of the project
    # (grading_basis.project_release_mode). An explicit null resets the
    # project to the mode its configs imply.
    grading_release_mode: Optional[GradingReleaseMode] = None
    # False blocks pasting text copied outside BenGER in the labeling UI.
    allow_external_paste: Optional[bool] = None
    # False hides the writer's own file upload (overlay solution upload).
    allow_solution_upload: Optional[bool] = None
    # Handwritten solution uploads: the switch, and the vision model
    # (null = the organization's default).
    handwriting_ocr_enabled: Optional[bool] = None
    handwriting_ocr_model: Optional[str] = Field(default=None, max_length=255)

    @field_validator("handwriting_ocr_model", mode="before")
    @classmethod
    def _blank_ocr_model_is_off(cls, v):
        # "" from a cleared select means "organization default", same as null.
        if isinstance(v, str) and not v.strip():
            return None
        return v.strip() if isinstance(v, str) else v
    # Per-project feature visibility (controls which configuration cards
    # render on the project detail page; pure UI gate)
    enable_annotation: Optional[bool] = None
    enable_generation: Optional[bool] = None
    enable_evaluation: Optional[bool] = None
    enable_prompts: Optional[bool] = None
    # Peer review: the project's participants may grade each other's
    # submissions (feedback only). Only an effective project role of
    # ORG_ADMIN may change it.
    peer_review_enabled: Optional[bool] = None

    # Task assignment
    assignment_mode: Optional[str] = Field(
        None, pattern="^(open|manual|auto)$",
        description="Task assignment mode: open, manual, or auto"
    )
    # Task ordering
    randomize_task_order: Optional[bool] = Field(
        None, description="Randomize task order per user for even annotation distribution"
    )

    # Visibility (typically changed via /visibility endpoint, included for schema parity)
    is_public: Optional[bool] = None
    public_role: Optional[PublicRole] = None

    @field_validator("conditional_instructions")
    @classmethod
    def validate_conditional_instructions(cls, v):
        """Validate conditional instruction variants have required fields."""
        if v is None:
            return v
        if not isinstance(v, list):
            raise ValueError("conditional_instructions must be a list")
        seen_ids = set()
        for i, variant in enumerate(v):
            if not isinstance(variant, dict):
                raise ValueError(f"Variant {i} must be an object")
            vid = variant.get("id")
            if not vid or not isinstance(vid, str) or not vid.strip():
                raise ValueError(f"Variant {i} must have a non-empty string 'id'")
            if vid in seen_ids:
                raise ValueError(f"Duplicate variant id: {vid}")
            seen_ids.add(vid)
            content = variant.get("content")
            if not content or not isinstance(content, str) or not content.strip():
                raise ValueError(f"Variant {i} must have a non-empty string 'content'")
            weight = variant.get("weight")
            if weight is None or not isinstance(weight, (int, float)) or weight <= 0:
                raise ValueError(f"Variant {i} must have a positive numeric 'weight'")
            ai_allowed = variant.get("ai_allowed")
            if ai_allowed is not None and not isinstance(ai_allowed, bool):
                raise ValueError(f"Variant {i} 'ai_allowed' must be a boolean")
        # Validate weights sum to 100
        if v:
            total_weight = sum(variant.get("weight", 0) for variant in v)
            if abs(total_weight - 100) > 0.01:
                raise ValueError(
                    f"Conditional instruction weights must sum to 100 (got {total_weight})"
                )
        return v

    @model_validator(mode="after")
    def _validate_window(self):
        # Only enforceable when both bounds are present in the same payload; a
        # partial update touching one bound is validated by the DB constraint.
        if (
            self.window_start_at is not None
            and self.window_end_at is not None
            and self.window_end_at <= self.window_start_at
        ):
            raise ValueError("window_end_at must be after window_start_at")
        return self


class ProjectResponse(ProjectBase):
    """Schema for project responses"""

    id: str
    created_by: str
    created_by_name: Optional[str] = None
    organization_id: Optional[str] = None  # Deprecated: use organizations instead
    organization: Optional[Dict[str, Any]] = None  # Legacy: primary organization
    organizations: Optional[List[Dict[str, Any]]] = None  # New: all assigned organizations
    task_count: int = 0
    annotation_count: int = 0
    min_annotations_per_task: int = 1
    completed_tasks_count: int = 0
    progress_percentage: float = 0.0
    # Evaluation tallies — feed the Statistiken "Evaluations" tile and
    # contribute to progress_percentage when enable_evaluation is true.
    evaluation_count: int = 0
    evaluations_completed_count: int = 0
    # Completed analysis runs of the project (routers.projects.helpers.
    # count_analysis_runs_by_project) — the Statistiken "Analyses" tile.
    analysis_count: int = 0
    is_private: bool = False
    is_public: bool = False
    public_role: Optional[str] = None
    # Student-experience tags (extended). Null on plain benchmark projects.
    kind: Optional[str] = None
    origin: Optional[str] = None
    icon: Optional[str] = None
    is_archived: bool = False
    created_at: datetime
    updated_at: Optional[datetime] = None
    # Soft delete (read-only; delete/restore/purge have explicit endpoints).
    deleted_at: Optional[datetime] = None
    # Caller-relative access info (set by list/detail handlers, never stored):
    # "full" = normal project access, "participant" = narrow tier reached via
    # a share link / entitlement / org exam (solver surfaces only).
    access_tier: Optional[str] = None
    participant_via: Optional[str] = None  # share | entitlement | org_exam
    effective_role: Optional[str] = None  # ORG_ADMIN | CONTRIBUTOR | ANNOTATOR
    can_manage_shares: bool = False
    # The backend's own edit decision (check_user_can_edit_project) for the
    # caller, so the UI gates per project and never on the selected org.
    can_edit: bool = False
    # Who the caller reviews submissions as (services.peer_review):
    # "staff", "peer" (peer review on and the caller a participant) or None.
    # Set on single-project responses only.
    viewer_review_role: Optional[str] = None

    # Additional fields not in ProjectBase
    instructions: Optional[str] = None  # Mapped from expert_instruction
    # Note: color and sampling fields removed in migration 95726e4be27e
    maximum_annotations: int = 1
    show_submit_button: bool = True
    require_comment_on_skip: bool = False
    require_confirm_before_submit: bool = False
    skip_queue: str = "requeue_for_others"
    # Post-annotation questionnaire (Issue #1208)
    questionnaire_enabled: bool = False
    questionnaire_config: Optional[str] = None
    conditional_instructions: Optional[List[Dict[str, Any]]] = None
    llm_model_ids: Optional[List[str]] = Field(
        None, description="List of LLM model IDs for generation"
    )
    evaluation_config: Optional[Dict[str, Any]] = Field(
        None, description="Evaluation configuration with selected methods"
    )
    generation_config: Optional[Dict[str, Any]] = Field(
        None, description="Generation configuration including model selection"
    )

    # Extended feature flags (DB columns with defaults, used by extended package)
    annotation_time_limit_enabled: bool = False
    annotation_time_limit_seconds: Optional[int] = None
    strict_timer_enabled: bool = False
    restorable_checkpoints_enabled: bool = False
    checkpoint_interval_seconds: int = 300
    # Timed access window (null ⇒ no window). Copied verbatim by from_orm.
    window_start_at: Optional[datetime] = None
    window_end_at: Optional[datetime] = None
    # Safe Exam Browser gate (read-only here; the extended edition owns the
    # settings endpoint that also computes the accepted Config Key).
    seb_required: bool = False
    # Check step for grading sheets (read-only here; the extended edition
    # sets it server-side): a task rubric becomes active only once confirmed.
    rubric_review_required: bool = False
    # Creation-wizard draft (read-only): set by POST /projects/wizard-drafts,
    # cleared by its finish route. Drafts are left out of every list.
    is_wizard_draft: bool = False
    # Exam tools (read-only here; the extended edition owns the endpoint
    # that validates and writes them). Shape in /shared/exam_tools.py.
    exam_tools: Optional[Dict[str, Any]] = None
    review_enabled: bool = False
    review_mode: Optional[str] = "in_place"
    allow_self_review: bool = False
    korrektur_enabled: bool = False
    korrektur_config: Optional[List[Dict[str, Any]]] = None
    immediate_evaluation_enabled: bool = False
    annotator_full_visibility_after_submit: bool = False
    # null = follows annotator_full_visibility_after_submit
    annotator_step_detail_after_submit: Optional[bool] = None
    # The stored release mode (null: not set) and the one the worker
    # applies (the stored one, else the one the configs imply).
    grading_release_mode: Optional[GradingReleaseMode] = None
    effective_grading_release_mode: GradingReleaseMode = "immediate"
    allow_external_paste: bool = True
    allow_solution_upload: bool = True
    handwriting_ocr_enabled: bool = True
    handwriting_ocr_model: Optional[str] = None
    enable_annotation: bool = True
    enable_generation: bool = True
    enable_evaluation: bool = True
    enable_prompts: bool = True
    peer_review_enabled: bool = False

    # Task assignment
    assignment_mode: str = "open"

    # Task ordering
    randomize_task_order: bool = False

    # Compatibility fields
    num_tasks: Optional[int] = None
    num_annotations: Optional[int] = None

    # Generation-related fields for /generation page
    generation_prompts_ready: bool = False
    generation_config_ready: bool = False
    generation_models_count: int = 0
    generation_completed: bool = False
    generation_count: int = 0  # Total Generation rows across all tasks (Statistiken tile)

    class Config:
        from_attributes = True

    @classmethod
    def from_orm(cls, obj):
        # Convert SQLAlchemy object to dict with custom mappings
        data = {}

        # Copy basic fields
        for field_name in cls.__fields__:
            if hasattr(obj, field_name):
                # Skip organizations field - it will be handled separately
                if field_name == "organizations":
                    continue
                value = getattr(obj, field_name)
                if value is not None:
                    data[field_name] = value

        # Handle special mappings
        data["instructions"] = getattr(obj, "expert_instruction", "") or ""
        # num_tasks / num_annotations are legacy aliases for task_count /
        # annotation_count. The SQLAlchemy Project model has neither
        # attribute by default — those values are computed and assigned
        # onto the *response* by calculate_project_stats(_batch). The
        # legacy aliases are mirrored there so they always stay in sync.
        # Setting them here from a missing attribute would default to 0
        # and stick (the stats pass writes task_count without touching
        # num_tasks), which is exactly the "Task -11 of 0" bug we hit.

        # Note: progress_percentage is calculated in the API endpoints after
        # task_count and completed_tasks_count are fetched from the database

        # Handle organization relationship
        if hasattr(obj, "organization") and obj.organization:
            data["organization"] = {
                "id": obj.organization.id,
                "name": obj.organization.name,
            }
        else:
            data["organization"] = None

        # Handle organizations relationship (many-to-many). Attach the
        # group scope per attachment when the project_organizations rows are
        # already eager-loaded (read via __dict__ only — never trigger a
        # lazy load, which raises on the async lane).
        # ``attached_via`` tells a manual share from an attachment that
        # linking the exam to an LMS activity created (the settings panel
        # locks the latter); None when the rows are not loaded.
        if hasattr(obj, "organizations") and obj.organizations:
            group_by_org = {}
            via_by_org = {}
            loaded_pos = (
                obj.__dict__.get("project_organizations")
                if hasattr(obj, "__dict__")
                else None
            )
            if loaded_pos:
                group_by_org = {
                    po.organization_id: po.group_id for po in loaded_pos
                }
                via_by_org = {
                    po.organization_id: po.__dict__.get("attached_via")
                    for po in loaded_pos
                }
            data["organizations"] = [
                {
                    "id": org.id,
                    "name": org.name,
                    "group_id": group_by_org.get(org.id),
                    "attached_via": via_by_org.get(org.id),
                }
                for org in obj.organizations
            ]
        else:
            data["organizations"] = None

        # Calculate generation_models_count from generation_config (single source of truth)
        generation_config = getattr(obj, "generation_config", None)
        if generation_config and isinstance(generation_config, dict):
            selected_config = generation_config.get("selected_configuration", {})
            models = selected_config.get("models", [])
            if models and isinstance(models, list):
                data["generation_models_count"] = len(models)
            else:
                data["generation_models_count"] = 0
        else:
            data["generation_models_count"] = 0

        return cls(**data)


# Task schemas
class TaskBase(BaseModel):
    """Base task schema"""

    data: Dict[str, Any] = Field(..., description="Task data (flexible JSON)")
    meta: Optional[Dict[str, Any]] = Field(None, description="Task metadata")


class TaskCreate(TaskBase):
    """Schema for creating a task"""


class TaskUpdate(BaseModel):
    """Schema for updating a task"""

    data: Optional[Dict[str, Any]] = None
    meta: Optional[Dict[str, Any]] = None


class TaskResponse(TaskBase):
    """Schema for task responses"""

    id: str
    project_id: str
    created_by: Optional[str] = None
    updated_by: Optional[str] = None
    is_labeled: bool = False
    total_annotations: int = 0
    cancelled_annotations: int = 0
    total_generations: int = 0  # Calculated from Generation table, not stored
    comment_count: int = 0
    unresolved_comment_count: int = 0
    last_comment_updated_at: Optional[datetime] = None
    comment_authors: Optional[Dict[str, Any]] = None
    file_upload_id: Optional[str] = None
    inner_id: int
    created_at: datetime
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True


# Annotation schemas
class AnnotationBase(BaseModel):
    """Base annotation schema"""

    result: List[Dict[str, Any]] = Field(
        ..., description="Annotation result in Label Studio format"
    )
    draft: Optional[List[Dict[str, Any]]] = Field(None, description="Draft annotation data")
    was_cancelled: bool = Field(False, description="Whether annotation was cancelled")
    lead_time: Optional[float] = Field(None, description="Time taken to complete (seconds)")
    auto_submitted: Optional[bool] = Field(
        False, description="Whether this was auto-submitted by strict timer expiry (Issue #1205)"
    )


class AnnotationCreate(AnnotationBase):
    """Schema for creating an annotation"""

    # Enhanced timing (Issue #1208)
    active_duration_ms: Optional[int] = Field(
        None, description="Time in ms when browser tab was visible"
    )
    focused_duration_ms: Optional[int] = Field(
        None, description="Time in ms with active user interaction"
    )
    tab_switches: Optional[int] = Field(
        None, ge=0, description="Number of tab visibility changes"
    )
    instruction_variant: Optional[str] = Field(
        None, description="ID of the instruction variant shown to the annotator"
    )
    ai_assisted: Optional[bool] = Field(
        False, description="Whether the annotator was allowed AI assistance (derived server-side from instruction variant)"
    )


class AnnotationUpdate(BaseModel):
    """Schema for updating an annotation"""

    result: Optional[List[Dict[str, Any]]] = None
    draft: Optional[List[Dict[str, Any]]] = None
    ground_truth: Optional[bool] = None
    # Review workflow updates (review_result is one of: approved, rejected, fixed)
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    review_result: Optional[str] = None
    review_annotation: Optional[List[Dict[str, Any]]] = None
    review_comment: Optional[str] = None


class AnnotationResponse(AnnotationBase):
    """Schema for annotation responses"""

    id: str
    task_id: str  # Changed to string to match database schema
    project_id: str
    completed_by: str
    ground_truth: bool = False
    prediction_scores: Optional[Dict[str, float]] = None
    # Enhanced timing (Issue #1208)
    active_duration_ms: Optional[int] = None
    focused_duration_ms: Optional[int] = None
    tab_switches: int = 0
    instruction_variant: Optional[str] = None
    ai_assisted: bool = False
    # Review workflow (extended)
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[datetime] = None
    review_result: Optional[str] = None
    review_annotation: Optional[List[Dict[str, Any]]] = None
    review_comment: Optional[str] = None
    # The author's result before a review replaced ``result`` in place;
    # null while ``result`` is still the author's own answer.
    original_result: Optional[List[Dict[str, Any]]] = None
    # Withdrawal record: set when the author withdrew the submission or a
    # project editor returned it (``was_cancelled`` is then true as well).
    withdrawn_at: Optional[datetime] = None
    withdrawn_by: Optional[str] = None
    withdrawal_reason: Optional[str] = None
    created_at: datetime
    updated_at: Optional[datetime] = None

    class Config:
        from_attributes = True


#: Longest withdrawal reason accepted (characters, after trimming).
WITHDRAWAL_REASON_MAX_LENGTH = 2000


class AnnotationWithdraw(BaseModel):
    """Body of ``POST /annotations/{id}/withdraw``."""

    reason: str = Field(
        ...,
        description=(
            "Why the submission is withdrawn or returned; shown to the author "
            "and to the project's editors."
        ),
    )

    @field_validator("reason")
    @classmethod
    def _reason_not_blank(cls, value: str) -> str:
        value = (value or "").strip()
        if not value:
            raise ValueError("A reason is required")
        if len(value) > WITHDRAWAL_REASON_MAX_LENGTH:
            raise ValueError(
                f"The reason may be at most {WITHDRAWAL_REASON_MAX_LENGTH} characters"
            )
        return value


# Project questionnaires (before_task, after_submit, korrektur)
class QuestionnaireUpdate(BaseModel):
    """Settings of one moment's questionnaire (``PUT /questionnaires/{trigger}``)."""

    enabled: bool = Field(False, description="Show the questionnaire at its moment")
    config: Optional[str] = Field(
        None,
        description="Label-config XML; omitted keeps the saved text, empty clears it",
    )
    required: Optional[bool] = Field(
        None, description="False lets the participant skip the whole questionnaire"
    )
    frequency: Optional[str] = Field(
        None, description="once_per_project, once_per_task or once_per_submission"
    )


class QuestionnaireConfigValidate(BaseModel):
    config: str = Field(..., description="Label-config XML to check")


class QuestionnaireAnswerCreate(BaseModel):
    """One answer (``POST /questionnaires/{trigger}/responses``)."""

    task_id: Optional[str] = Field(None, description="The task (before_task, after_submit)")
    annotation_id: Optional[str] = Field(
        None, description="The caller's submission (after_submit)"
    )
    task_evaluation_id: Optional[str] = Field(
        None, description="The Korrektur grade row the grader saved (korrektur)"
    )
    result: List[Dict[str, Any]] = Field(
        default_factory=list, description="Answers in Label Studio result format"
    )
    skipped: bool = Field(False, description="Skip an optional questionnaire")
    questionnaire_version: Optional[int] = Field(
        None,
        description=(
            "The version the caller rendered (from /status); a version that is no "
            "longer current is refused with 409 questionnaire_version_changed. "
            "Omitted: the current version"
        ),
    )


# Post-annotation questionnaire schemas (Issue #1208)
class PostAnnotationResponseCreate(BaseModel):
    """Schema for submitting a post-annotation questionnaire response"""

    annotation_id: str = Field(..., description="ID of the annotation this response belongs to")
    result: List[Dict[str, Any]] = Field(
        ..., description="Questionnaire result in Label Studio format"
    )


class PostAnnotationResponseOut(BaseModel):
    """Schema for post-annotation questionnaire response"""

    id: str
    annotation_id: str
    task_id: str
    project_id: str
    user_id: str
    result: List[Dict[str, Any]]
    config_hash: Optional[str] = None
    created_at: datetime

    class Config:
        from_attributes = True


# Review/Feedback schemas (used by extended package routers)
class ReviewSubmit(BaseModel):
    """Schema for submitting a review action"""

    action: str = Field(..., description="Review action: approve, fix, reject, independent")
    result: Optional[List[Dict[str, Any]]] = Field(
        None, description="Updated/independent annotation result"
    )
    comment: Optional[str] = Field(None, description="Reviewer feedback comment")


class ReviewResponse(BaseModel):
    """Schema for review action response"""

    annotation_id: str
    review_result: str
    reviewed_by: str
    reviewed_at: datetime
    review_comment: Optional[str] = None

    class Config:
        from_attributes = True


class ReviewPendingItem(BaseModel):
    """Schema for an annotation pending review"""

    annotation: AnnotationResponse
    task: TaskResponse


class KorrekturCommentCreate(BaseModel):
    """Schema for creating a korrektur comment"""

    target_type: str = Field(..., description="Target type: annotation, generation, or evaluation")
    target_id: str = Field(..., description="ID of the target entity")
    parent_id: Optional[str] = Field(None, description="Parent comment ID for replies")
    text: str = Field(..., description="Comment text")
    highlight_start: Optional[int] = Field(None, description="Highlight start offset")
    highlight_end: Optional[int] = Field(None, description="Highlight end offset")
    highlight_text: Optional[str] = Field(None, description="Selected text content")
    highlight_label: Optional[str] = Field(None, description="Highlight label")
    highlight_field: Optional[str] = Field(
        None,
        max_length=200,
        description="Label-config name of the field the highlighted passage is in",
    )

    @field_validator("target_type")
    @classmethod
    def validate_target_type(cls, v):
        if v not in ("annotation", "generation", "evaluation"):
            raise ValueError("target_type must be annotation, generation, or evaluation")
        return v


class KorrekturCommentUpdate(BaseModel):
    """Schema for updating a korrektur comment"""

    text: str = Field(..., description="Updated comment text")


class KorrekturCommentResponse(BaseModel):
    """Schema for korrektur comment response"""

    id: str
    project_id: str
    task_id: str
    target_type: str
    target_id: str
    parent_id: Optional[str] = None
    text: str
    highlight_start: Optional[int] = None
    highlight_end: Optional[int] = None
    highlight_text: Optional[str] = None
    highlight_label: Optional[str] = None
    highlight_field: Optional[str] = None
    is_resolved: bool = False
    resolved_at: Optional[datetime] = None
    resolved_by: Optional[str] = None
    created_by: str
    created_by_name: Optional[str] = None
    created_at: datetime
    updated_at: Optional[datetime] = None
    replies: List["KorrekturCommentResponse"] = []

    class Config:
        from_attributes = True


class KorrekturStats(BaseModel):
    """Schema for korrektur statistics"""

    total_tasks: int
    tasks_with_korrektur: int
    tasks_without_korrektur: int
    total_comments: int
    unresolved_comments: int
    korrektur_enabled: bool


class KorrekturPendingItem(BaseModel):
    """Schema for a task in the korrektur list"""

    task: TaskResponse
    annotation_count: int = 0
    generation_count: int = 0
    evaluation_count: int = 0
    korrektur_count: int = 0
    unresolved_korrektur_count: int = 0


class KorrekturTaskDetail(BaseModel):
    """Schema for full task data in korrektur view"""

    task: TaskResponse
    annotations: List[Dict[str, Any]] = []
    generations: List[Dict[str, Any]] = []
    evaluations: List[Dict[str, Any]] = []
    korrektur_config: Optional[List[Dict[str, Any]]] = None
    annotator_name: Optional[str] = None


# Import/Export schemas
class ProjectImportData(BaseModel):
    """Schema for importing basic task data into a project"""

    data: List[Dict[str, Any]] = Field(..., description="List of data items to import")
    meta: Optional[Dict[str, Any]] = Field(None, description="Metadata for all imported items")
    evaluation_runs: Optional[List[Dict[str, Any]]] = Field(
        None, description="Evaluation run records for roundtrip import"
    )
    # Top-level human-evaluation arrays (mirrors `POST /import-project` payload shape).
    human_evaluation_configs: Optional[List[Dict[str, Any]]] = None
    human_evaluation_sessions: Optional[List[Dict[str, Any]]] = None
    human_evaluation_results: Optional[List[Dict[str, Any]]] = None
    preference_rankings: Optional[List[Dict[str, Any]]] = None
    likert_scale_evaluations: Optional[List[Dict[str, Any]]] = None
    # Korrektur threaded comments (review feedback feature).
    korrektur_comments: Optional[List[Dict[str, Any]]] = None


class ComprehensiveProjectExport(BaseModel):
    """Schema for comprehensive round-trip project export"""

    format_version: str = Field(default="2.0.0", description="Export format version")
    exported_at: str = Field(..., description="Export timestamp")
    exported_by: str = Field(..., description="User who exported")

    # Core project data
    project: Dict[str, Any] = Field(..., description="Project configuration and metadata")
    tasks: List[Dict[str, Any]] = Field(default=[], description="All project tasks")
    annotations: List[Dict[str, Any]] = Field(default=[], description="All annotations")
    generations: List[Dict[str, Any]] = Field(default=[], description="All LLM generations")
    predictions: List[Dict[str, Any]] = Field(default=[], description="All ML predictions")

    # Configuration data
    prompts: List[Dict[str, Any]] = Field(default=[], description="Task prompts")
    response_generations: List[Dict[str, Any]] = Field(default=[], description="Generation jobs")

    # User and assignment data
    task_assignments: List[Dict[str, Any]] = Field(default=[], description="Task assignments")
    users: List[Dict[str, Any]] = Field(default=[], description="User references for import")

    # Statistics
    statistics: Dict[str, Any] = Field(default={}, description="Export statistics")


class ComprehensiveProjectImport(BaseModel):
    """Schema for comprehensive round-trip project import"""

    # Import data (same structure as export)
    export_data: ComprehensiveProjectExport = Field(..., description="Exported project data")

    # Import options
    import_options: Dict[str, Any] = Field(default={}, description="Import configuration")
    user_mappings: Optional[Dict[str, str]] = Field(
        None, description="Map old user IDs to new user IDs"
    )
    conflict_resolution: Dict[str, str] = Field(default={}, description="How to handle conflicts")
    preserve_timestamps: bool = Field(True, description="Keep original timestamps")
    preserve_user_assignments: bool = Field(
        True, description="Keep user assignments if users exist"
    )


class ProjectExportRequest(BaseModel):
    """Schema for export requests"""

    format: str = Field(..., description="Export format: json, csv, tsv, coco, conll")
    download: bool = Field(True, description="Download as file")
    filters: Optional[Dict[str, Any]] = Field(None, description="Export filters")
    include_annotations: bool = Field(True, description="Include annotations")
    include_predictions: bool = Field(False, description="Include predictions")


# LLM specific schemas (BenGER features)
class LLMGenerationRequest(BaseModel):
    """Schema for LLM generation requests"""

    model_ids: Optional[List[str]] = Field(
        None, description="Models to use (overrides project config)"
    )
    prompt_template: Optional[str] = Field(None, description="Custom prompt template")
    temperature: float = Field(0.7, ge=0.0, le=2.0, description="Generation temperature")
    max_tokens: Optional[int] = Field(None, ge=1, le=8192, description="Maximum tokens")
    task_ids: Optional[List[int]] = Field(None, description="Specific tasks (default: all)")


class LLMEvaluationRequest(BaseModel):
    """Schema for LLM evaluation requests"""

    evaluation_types: List[str] = Field(..., description="Evaluation methods to apply")
    include_human_annotations: bool = Field(True, description="Include human annotations")
    include_llm_responses: bool = Field(True, description="Include LLM responses")


# Pagination response
class PaginatedResponse(BaseModel, Generic[T]):
    """Generic paginated response"""

    items: List[T]
    total: int
    page: int
    page_size: int
    pages: int


# Label configuration helpers
class LabelConfigField(BaseModel):
    """Schema for label config field definition"""

    name: str = Field(..., description="Field name")
    type: str = Field(..., description="Field type: Text, TextArea, Choices, etc.")
    to_name: Optional[str] = Field(None, description="Target field name")
    required: bool = Field(False, description="Is field required")
    placeholder: Optional[str] = Field(None, description="Placeholder text")
    choices: Optional[List[str]] = Field(None, description="Choices for Choices field")
    rows: Optional[int] = Field(None, description="Rows for TextArea")


class LabelConfigTemplate(BaseModel):
    """Schema for label configuration templates"""

    name: str = Field(..., description="Template name")
    description: Optional[str] = Field(None, description="Template description")
    config: str = Field(..., description="Label Studio XML config")
    task_type: str = Field(..., description="Task type this template is for")
    is_default: bool = Field(False, description="Is default for task type")


# Skip task schemas
class SkipTaskRequest(BaseModel):
    """Schema for skipping a task with optional comment"""

    comment: Optional[str] = Field(None, description="Optional reason for skipping")


class SkipTaskResponse(BaseModel):
    """Schema for skip task response"""

    id: str = Field(..., description="Skip record ID")
    task_id: str = Field(..., description="Task ID that was skipped")
    project_id: str = Field(..., description="Project ID")
    skipped_by: str = Field(..., description="User who skipped the task")
    comment: Optional[str] = Field(None, description="Skip comment if provided")
    skipped_at: datetime = Field(..., description="When task was skipped")

    class Config:
        from_attributes = True
