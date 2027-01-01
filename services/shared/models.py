"""
Database models for BenGER API
"""

import uuid
from enum import Enum

import sqlalchemy as sa
from sqlalchemy import JSON, Boolean, CheckConstraint, Column, DateTime
from sqlalchemy import Enum as SQLEnum
from sqlalchemy import BigInteger, Float, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy import event as sa_event
from sqlalchemy import text
from sqlalchemy.orm import deferred, relationship
from sqlalchemy.sql import func

import compliance_records
import content_blobs
from database import DATABASE_URL, Base

# SQLite test engines have no JSONB; key off the URL database.py actually
# resolved (DATABASE_URL, DATABASE_URI or the POSTGRES_* parts) so deployed
# containers, which set only DATABASE_URI, map these columns as real JSONB.
if DATABASE_URL.startswith("sqlite"):
    from sqlalchemy import JSON as JSONB
else:
    from sqlalchemy.dialects.postgresql import JSONB

# Association tables have been removed - relationships are now stored as JSON arrays in Task model


# UserRole enum removed - replaced with is_superadmin boolean flag


class OrganizationRole(str, Enum):
    """User roles within an organization - standardized across all organizations

    Available roles:
    - ORG_ADMIN: Can manage organization and invite users
    - CONTRIBUTOR: Contributes to projects its organization's admins run
      (reads them in full, annotates, grades); does not administer them
    - ANNOTATOR: Can annotate tasks

    Usage:
        from models import OrganizationRole
        role = OrganizationRole.ORG_ADMIN
        # Do NOT use strings like 'org_admin' or 'ORG_ADMIN'
    """

    ORG_ADMIN = "ORG_ADMIN"  # Can manage organization and invite users
    CONTRIBUTOR = "CONTRIBUTOR"  # Contributes: reads in full, annotates, grades
    ANNOTATOR = "ANNOTATOR"  # Can annotate tasks

    @classmethod
    def get_valid_roles(cls) -> list[str]:
        """Get list of valid role values for validation and error messages"""
        return [role.value for role in cls]

    @classmethod
    def from_string(cls, role_str: str) -> "OrganizationRole":
        """Convert string to OrganizationRole enum with better error message

        Args:
            role_str: String representation of role

        Returns:
            OrganizationRole enum value

        Raises:
            ValueError: If role_str is not a valid role with helpful message
        """
        try:
            return cls(role_str.upper())
        except ValueError:
            valid_roles = cls.get_valid_roles()
            raise ValueError(
                f"Invalid organization role '{role_str}'. "
                f"Valid roles are: {', '.join(valid_roles)}"
            )

    @classmethod
    def is_valid_role(cls, role_str: str) -> bool:
        """Check if a string is a valid organization role

        Args:
            role_str: String to validate

        Returns:
            True if valid role, False otherwise
        """
        try:
            cls(role_str.upper())
            return True
        except ValueError:
            return False


# TaskVisibility enum removed - now using simple strings "public" or "private"


class LegalExpertiseLevel(str, Enum):
    """Legal expertise level for annotator background tracking in human baseline groups"""

    LAYPERSON = "layperson"
    LAW_STUDENT = "law_student"
    REFERENDAR = "referendar"
    GRADUATED_NO_PRACTICE = "graduated_no_practice"
    PRACTICING_LAWYER = "practicing_lawyer"
    JUDGE_PROFESSOR = "judge_professor"


class GermanProficiency(str, Enum):
    """German language proficiency level (CEFR scale)"""

    NATIVE = "native"
    C2 = "c2"
    C1 = "c1"
    B2 = "b2"
    BELOW_B2 = "below_b2"


class DegreeProgramType(str, Enum):
    """Type of law degree program"""

    STAATSEXAMEN = "staatsexamen"
    LLB = "llb"
    LLM = "llm"
    PROMOTION = "promotion"
    NOT_APPLICABLE = "not_applicable"


class Gender(str, Enum):
    """Gender options for demographic data collection (Issue #1206)"""

    MAENNLICH = "maennlich"
    WEIBLICH = "weiblich"
    DIVERS = "divers"
    KEINE_ANGABE = "keine_angabe"


class User(Base):
    """User database model"""

    __tablename__ = "users"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    username = Column(String, unique=True, index=True, nullable=False)
    email = Column(String, unique=True, index=True, nullable=False)
    email_verified = Column(Boolean, default=False, nullable=False)  # Email verification status
    email_verification_token = Column(
        String(512), nullable=True, index=True
    )  # JWT token for email verification
    email_verification_sent_at = Column(
        DateTime(timezone=True), nullable=True
    )  # Track when verification email was sent

    # Admin verification tracking fields
    email_verified_by_id = Column(
        String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )  # User who verified the email (for admin verification)
    email_verified_at = Column(
        DateTime(timezone=True), nullable=True
    )  # When the email was verified
    email_verification_method = Column(
        String, nullable=True, default="self"
    )  # How email was verified: 'self', 'admin', 'system', 'activation'
    # (activation or reset link used); 'lti_claim' = address supplied by an
    # LMS and not proven yet (email_verified is false until activation).

    # Password reset fields
    password_reset_token = Column(
        String(512), nullable=True, index=True
    )  # Token for password reset
    password_reset_expires = Column(
        DateTime(timezone=True), nullable=True
    )  # Expiry time for reset token
    password_set = Column(
        Boolean, server_default="false", nullable=False
    )  # Flag to track if user has set password
    # Account activation (passwordless LTI accounts claiming standalone
    # access): the address entered in the fallback flow parks here and is
    # adopted onto ``email`` only when the activation link is clicked.
    pending_activation_email = Column(String(255), nullable=True)
    # Email change from the profile page (migration 134): the new address
    # parks here, lowercased, while ``email`` stays the verified login
    # address. A link mailed to the new address swaps it in
    # (auth_module.email_change). Only the token's SHA-256 digest is stored;
    # ``pending_email_sent_at`` is set once that mail was accepted for
    # delivery and starts the link's validity.
    pending_email = Column(String(255), nullable=True)
    pending_email_token = Column(String(64), nullable=True, index=True)
    pending_email_sent_at = Column(DateTime(timezone=True), nullable=True)

    name = Column(String, nullable=False)
    hashed_password = Column(String, nullable=True)  # Now nullable for invited users
    is_superadmin = Column(Boolean, default=False, nullable=False)  # Global admin flag
    # Machine identity behind an organization access key (migration 118).
    # Such a row never logs in, never receives notifications and is hidden
    # from member lists; it exists so org keys act through the normal
    # membership-based permission checks. See services/api/services/
    # api_key_service.py.
    is_service_account = Column(
        Boolean, default=False, server_default=sa.false(), nullable=False
    )

    # Invitation onboarding tracking fields
    invitation_token = Column(String(255), nullable=True, index=True)  # Token from invitation
    invitation_expires_at = Column(
        DateTime(timezone=True), nullable=True
    )  # Expiry time for invitation token
    profile_completed = Column(
        Boolean, default=True, nullable=False
    )  # False for invited users until profile setup
    created_via_invitation = Column(
        Boolean, default=False, nullable=False
    )  # Track invitation-based users

    # default_organization_id removed - users can be in multiple orgs with different roles
    is_active = Column(Boolean, default=True, nullable=False)

    # Pseudonymization fields (GDPR-compliant privacy, EDPB Guidelines 01/2025)
    pseudonym = Column(
        String(100), unique=True, index=True, nullable=True
    )  # Unique pseudonym for privacy-first leaderboards and annotations
    use_pseudonym = Column(
        Boolean, default=True, nullable=False
    )  # User preference: True = show pseudonym, False = show real name

    # User-provided API keys (encrypted)
    encrypted_openai_api_key = Column(Text, nullable=True)
    encrypted_anthropic_api_key = Column(Text, nullable=True)
    encrypted_google_api_key = Column(Text, nullable=True)
    encrypted_deepinfra_api_key = Column(Text, nullable=True)
    # New providers added in migration 007
    encrypted_grok_api_key = Column(Text, nullable=True)
    encrypted_mistral_api_key = Column(Text, nullable=True)
    encrypted_cohere_api_key = Column(Text, nullable=True)

    # Notification preferences (timezone only)
    timezone = Column(
        String, nullable=True, default="UTC"
    )  # User's timezone (e.g., "America/New_York")

    # NOTE: Quiet hours and email digest features have been removed
    # These fields are kept commented for potential future use:
    # quiet_hours_start = Column(String, nullable=True)
    # quiet_hours_end = Column(String, nullable=True)
    # enable_quiet_hours = Column(Boolean, default=False, nullable=False)
    # enable_email_digest = Column(Boolean, default=False, nullable=False)
    # digest_frequency = Column(String, nullable=True, default="daily")
    # digest_time = Column(String, nullable=True, default="09:00")
    # digest_days = Column(String, nullable=True)
    # last_digest_sent = Column(DateTime(timezone=True), nullable=True)

    # Demographic and professional information
    age = Column(Integer, nullable=True)
    job = Column(Text, nullable=True)
    years_of_experience = Column(Integer, nullable=True)

    # Legal expertise fields (structured enums for research stratification)
    # Note: values_callable ensures SQLAlchemy uses enum .value (lowercase) not .name (uppercase)
    legal_expertise_level = Column(
        SQLEnum(LegalExpertiseLevel, values_callable=lambda obj: [e.value for e in obj]),
        nullable=True,
    )
    german_proficiency = Column(
        SQLEnum(GermanProficiency, values_callable=lambda obj: [e.value for e in obj]),
        nullable=True,
    )
    degree_program_type = Column(
        SQLEnum(DegreeProgramType, values_callable=lambda obj: [e.value for e in obj]),
        nullable=True,
    )
    current_semester = Column(Integer, nullable=True)  # Only for students (1-20)
    legal_specializations = Column(JSON, nullable=True)  # Array of legal specialization strings

    # German state exam fields
    german_state_exams_count = Column(Integer, nullable=True)  # 0, 1, or 2
    german_state_exams_data = Column(JSON, nullable=True)  # Array of exam details

    # Issue #1206: Mandatory demographic & psychometric profile fields
    gender = Column(String(20), nullable=True)
    subjective_competence_civil = Column(Integer, nullable=True)  # Likert 1-7
    subjective_competence_public = Column(Integer, nullable=True)  # Likert 1-7
    subjective_competence_criminal = Column(Integer, nullable=True)  # Likert 1-7
    grade_zwischenpruefung = Column(Numeric(4, 2), nullable=True)
    grade_vorgeruecktenubung = Column(Numeric(4, 2), nullable=True)
    grade_first_staatsexamen = Column(Numeric(4, 2), nullable=True)
    grade_second_staatsexamen = Column(Numeric(4, 2), nullable=True)
    ati_s_scores = Column(JSON, nullable=True)  # ATI-S psychometric scale (4 items, int 1-7)
    ptt_a_scores = Column(JSON, nullable=True)  # PTT-A psychometric scale (4 items, int 1-7)
    ki_experience_scores = Column(JSON, nullable=True)  # KI-Erfahrung scale (4 items, int 1-7)
    mandatory_profile_completed = Column(Boolean, nullable=False, default=False, server_default="false")
    profile_confirmed_at = Column(DateTime(timezone=True), nullable=True)

    # Research data use consent (extended-edition policy; NULL on community deployments)
    research_data_consent_accepted_at = Column(DateTime(timezone=True), nullable=True)

    # Preferred UI mode (extended-edition student experience). Persists the
    # student/expert view choice server-side so it follows the user across
    # devices. NULL = no stored preference (resolve from edition/role at render).
    # This is a default HINT only — never an authorization input; expert-view
    # gating is always recomputed from role/org membership on every render.
    preferred_ui_mode = Column(String(16), nullable=True)
    # Vertretbar new-user plan-choice greeting (extended one-time modal):
    # stamped when the student picks Free or starts the subscription checkout.
    # NULL = not yet shown. Server-side so the once-only greeting follows the
    # user across devices/browsers (localStorage couldn't).
    vertretbar_onboarding_completed_at = Column(DateTime(timezone=True), nullable=True)
    # Exam interface layout preference (extended edition). NULL = never
    # configured -> classic. Always the complete validated object (mode + the
    # three panel positions) so a user's modern docking survives classic
    # round-trips. Shape enforced by Pydantic (ExamLayoutPrefs); the only
    # writer is PUT /auth/me/exam-layout. Display preference only — never an
    # authorization or exam-integrity input.
    exam_layout_prefs = Column(JSON, nullable=True)
    # German state the user writes the Staatsexamen in (two-letter code, e.g.
    # "BY", "NW"; migration 114). Profile data written via PUT /auth/profile;
    # later the default for the state-specific exam interface. Display/profile
    # only — never an authorization input.
    exam_bundesland = Column(String(2), nullable=True)
    # First-visit onboarding progress (extended setup modal + role tours;
    # migration 114). NULL = never seen. Shape enforced by Pydantic
    # (OnboardingStateUpdate); the only writer is PUT /auth/me/onboarding,
    # which deep-merges. Never an authorization input.
    onboarding_state = Column(JSON, nullable=True)
    # Set when the account was anonymized (migration 106): name, email and
    # credentials are scrubbed and the account is deactivated, while answers
    # and grades stay as anonymous records. NULL = a normal account.
    anonymized_at = Column(DateTime(timezone=True), nullable=True)
    # LMS origin (migration 106): set when an LMS launch created the account.
    # It outlives the identity link (a deleted connection cascades its links
    # away), so the account keeps counting as an LMS account and stays
    # masked (D8). ``lms_origin_org_id`` is the org whose connection created
    # it; its admins may still see the real name once the link is gone.
    lms_provisioned_at = Column(DateTime(timezone=True), nullable=True)
    lms_origin_org_id = Column(
        String,
        ForeignKey("organizations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        # Case-insensitive email lookups (migration 106).
        Index("ix_users_email_lower", text("lower(email)")),
        # Service accounts are rare; the partial index keeps the "exclude
        # them" filters on member lists cheap (migration 118).
        Index(
            "ix_users_is_service_account",
            "is_service_account",
            postgresql_where=text("is_service_account"),
        ),
    )

    # Relationships
    # created_tasks relationship removed
    organization_memberships = relationship("OrganizationMembership", back_populates="user")
    sent_invitations = relationship(
        "Invitation", foreign_keys="Invitation.invited_by", back_populates="inviter"
    )
    # Note: ignored_enterprise_projects relationship removed in migration 411540fa6c40

    # Email verification relationship
    email_verified_by = relationship(
        "User",
        foreign_keys=[email_verified_by_id],
        remote_side=[id],
        backref="verified_emails",
    )

    # Native annotation system relationships removed - migrated to project_models.py

    # Feature flag relationships
    created_feature_flags = relationship("FeatureFlag", back_populates="creator")

    # Issue #1206: profile history relationship
    profile_history = relationship("UserProfileHistory", back_populates="user", cascade="all, delete-orphan")

    def __repr__(self):
        return f"<User(id={self.id}, username={self.username}, email={self.email})>"


class UserProfileHistory(Base):
    """Tracks profile changes for research audit trails (Issue #1206)"""

    __tablename__ = "user_profile_history"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    changed_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    change_type = Column(String(50), nullable=False)  # 'profile_update', 'confirmation', 'signup'
    snapshot = Column(JSON, nullable=False)  # Full profile snapshot at time of change
    changed_fields = Column(JSON, nullable=False)  # List of fields that changed

    user = relationship("User", back_populates="profile_history")


class RefreshToken(Base):
    """Refresh token model for persistent authentication"""

    __tablename__ = "refresh_tokens"

    id = Column(String, primary_key=True)
    token_hash = Column(String, nullable=False, unique=True, index=True)  # Hashed refresh token
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_used_at = Column(DateTime(timezone=True), nullable=True)
    user_agent = Column(String, nullable=True)  # Browser/device identification
    ip_address = Column(String, nullable=True)  # IP address for security tracking
    # Rotation: every refresh replaces the token with a successor in the same
    # family (the id of the family's first token; NULL on rows from before
    # rotation, whose family is their own id). ``rotated_at`` marks a token
    # that was replaced rather than revoked; presenting it again after the
    # reuse grace period revokes the whole family
    # (services/refresh_token_service.py).
    family_id = Column(String, nullable=True, index=True)
    rotated_at = Column(DateTime(timezone=True), nullable=True)

    # Relationships
    user = relationship("User", backref="refresh_tokens")

    def __repr__(self):
        return f"<RefreshToken(id={self.id}, user_id={self.user_id}, expires_at={self.expires_at}, is_active={self.is_active})>"


class Organization(Base):
    """Organization database model for multi-tenant structure"""

    __tablename__ = "organizations"

    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    display_name = Column(String, nullable=False)
    slug = Column(String, unique=True, index=True, nullable=False)  # URL-friendly identifier
    description = Column(Text, nullable=True)
    settings = Column(JSON, nullable=True, default={})  # Organization-specific configuration
    is_active = Column(Boolean, default=True, nullable=False)
    # On: the org's admins (and superadmins working in it) see its members'
    # real names wherever the app shows a pseudonym. Off by default. Read
    # through shared/real_name_access.py, changed through
    # PUT /organizations/{id}/real-names (which records the change).
    admins_see_real_names = Column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Relationships
    memberships = relationship("OrganizationMembership", back_populates="organization")
    groups = relationship("OrganizationGroup", back_populates="organization")
    invitations = relationship("Invitation", back_populates="organization")
    # tasks relationship now handled via many-to-many backref

    def __repr__(self):
        return f"<Organization(id={self.id}, name={self.name}, slug={self.slug})>"


class OrganizationMembership(Base):
    """User membership in organizations with role-based access"""

    __tablename__ = "organization_memberships"

    id = Column(String, primary_key=True)
    user_id = Column(String, ForeignKey("users.id"), nullable=False)
    organization_id = Column(String, ForeignKey("organizations.id"), nullable=False)
    role = Column(SQLEnum(OrganizationRole), nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    joined_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Relationships
    user = relationship("User", back_populates="organization_memberships")
    organization = relationship("Organization", back_populates="memberships")

    # Unique constraint to prevent duplicate memberships
    __table_args__ = (
        sa.UniqueConstraint("user_id", "organization_id", name="unique_user_organization"),
    )

    def __repr__(self):
        return f"<OrganizationMembership(user_id={self.user_id}, org_id={self.organization_id}, role={self.role})>"


class OrganizationGroup(Base):
    """A named sub-unit of an organization (e.g. a chair / Lehrstuhl).

    Groups partition project visibility and provider API keys INSIDE an org:
    a ``project_organizations`` row or ``organization_api_keys`` row carrying
    a ``group_id`` is scoped to that group's members (org admins and
    superadmins always see through group boundaries). Everything group-related
    is opt-in — a NULL ``group_id`` anywhere means "whole org", so orgs
    without groups behave exactly as before this table existed.
    """

    __tablename__ = "organization_groups"

    id = Column(String, primary_key=True)
    organization_id = Column(
        String, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    # Who pays for AI calls on the group's projects: NULL = follow the org's
    # settings.require_private_keys, True = members pay with personal keys,
    # False = the org provides keys (group key first, then the org-wide key).
    # Read through org_groups.require_private_keys_for, never directly.
    require_private_keys = Column(Boolean, nullable=True)
    # The group's legal system ('DE' / 'FR'): NULL = follow the org's
    # settings.jurisdiction. Read through org_jurisdiction.group_jurisdiction.
    jurisdiction = Column(String(8), nullable=True)
    # On: the group's admins see the real names of the group's members
    # wherever the app shows a pseudonym. Off by default. Read through
    # shared/real_name_access.py.
    admins_see_real_names = Column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Relationships
    organization = relationship("Organization", back_populates="groups")
    # passive_deletes: the DB-level ON DELETE CASCADE removes memberships on
    # group deletion — without it, an ORM ``db.delete(group)`` tries to NULL
    # the children's NOT-NULL group_id and 500s (caught on staging 2026-09-01
    # deleting a group that had members but no attachments).
    memberships = relationship(
        "OrganizationGroupMembership",
        back_populates="group",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    __table_args__ = (
        sa.UniqueConstraint("organization_id", "name", name="uq_org_group_name"),
        # Target for the composite FKs on project_organizations /
        # organization_api_keys — lets the DB itself guarantee a group can
        # only ever scope rows of its own org.
        sa.UniqueConstraint("organization_id", "id", name="uq_org_group_org_scope"),
    )

    def __repr__(self):
        return f"<OrganizationGroup(id={self.id}, org_id={self.organization_id}, name={self.name})>"


class OrganizationGroupMembership(Base):
    """A user's membership in an organization group.

    Group membership is both visibility AND capability for grouped projects:
    ``role`` (ORG_ADMIN / CONTRIBUTOR / ANNOTATOR) is the user's role on
    every project attached via this group, independent of the org-level
    ``organization_memberships.role`` (higher or lower), which keeps
    applying to org-wide projects and org-level actions. Org admins hold
    ORG_ADMIN in every group implicitly. A group ORG_ADMIN ("group Admin")
    also manages the group's members, roles, invitations, API keys and LMS
    connections - never org-wide powers (``shared/org_groups.py``).
    """

    __tablename__ = "organization_group_memberships"

    id = Column(String, primary_key=True)
    group_id = Column(
        String, ForeignKey("organization_groups.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = Column(
        String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role = Column(SQLEnum(OrganizationRole), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Relationships
    group = relationship("OrganizationGroup", back_populates="memberships")
    user = relationship("User")

    __table_args__ = (
        sa.UniqueConstraint("group_id", "user_id", name="uq_group_membership"),
    )

    def __repr__(self):
        return (
            f"<OrganizationGroupMembership(group_id={self.group_id}, "
            f"user_id={self.user_id}, role={self.role})>"
        )


class OrganizationSettingEvent(Base):
    """History of changes to an organization's or a group's settings.

    One row per change: who (``actor_user_id``), when, which setting, and
    the old and new value. ``group_id`` names the group whose setting
    changed (NULL = the organization's own); ``group_name`` is a snapshot,
    so an entry stays readable after the group is deleted. Ids and values
    only, no personal data. Read by the org's admins and superadmins
    (``GET /organizations/{id}/setting-events``). Written today for the
    real-name switches (``admins_see_real_names``).
    """

    __tablename__ = "organization_setting_events"

    id = Column(String, primary_key=True)
    organization_id = Column(
        String,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
    )
    group_id = Column(
        String,
        ForeignKey("organization_groups.id", ondelete="SET NULL"),
        nullable=True,
    )
    group_name = Column(String(255), nullable=True)
    actor_user_id = Column(
        String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    setting = Column(String(64), nullable=False)
    old_value = Column(JSON, nullable=True)
    new_value = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        Index(
            "ix_organization_setting_events_org_created",
            "organization_id",
            "created_at",
        ),
    )


class OrganizationApiKey(Base):
    """Encrypted API keys stored at the organization level (Issue #1180).

    ``group_id`` NULL = the org-wide key pool (pre-groups behavior). A row
    with ``group_id`` set belongs to that group: it is only spent for
    projects attached via that group (key resolution follows the project's
    attachment, not the dispatching user), and only group admins / org
    admins manage it. Every query against this table MUST carry an explicit
    ``group_id`` predicate — a bare ``(organization_id, provider)`` filter
    silently mixes org-wide and group rows.
    """

    __tablename__ = "organization_api_keys"

    id = Column(String, primary_key=True)
    organization_id = Column(
        String, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider = Column(String, nullable=False)
    # Composite FK with organization_id (see __table_args__) so a key can
    # only ever be scoped to a group of its own org.
    group_id = Column(String, nullable=True, index=True)
    encrypted_key = Column(Text, nullable=False)
    created_by = Column(String, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Relationships
    organization = relationship("Organization")
    group = relationship(
        "OrganizationGroup",
        primaryjoin="foreign(OrganizationApiKey.group_id) == OrganizationGroup.id",
        viewonly=True,
    )

    __table_args__ = (
        # A key's group must belong to the key's org (MATCH SIMPLE: rows
        # with group_id NULL are unconstrained). CASCADE: group keys die
        # with their group — SET NULL would silently promote them org-wide.
        sa.ForeignKeyConstraint(
            ["organization_id", "group_id"],
            ["organization_groups.organization_id", "organization_groups.id"],
            name="fk_organization_api_keys_group_scope",
            ondelete="CASCADE",
        ),
        # One org-wide key per (org, provider) plus one per (org, provider,
        # group) — split into two partial uniques because NULLs are distinct
        # to a plain unique constraint (pattern: TaskAssignment's pair).
        sa.Index(
            "uq_org_provider_key_orgwide",
            "organization_id",
            "provider",
            unique=True,
            postgresql_where=sa.text("group_id IS NULL"),
        ),
        sa.Index(
            "uq_org_provider_key_group",
            "organization_id",
            "provider",
            "group_id",
            unique=True,
            postgresql_where=sa.text("group_id IS NOT NULL"),
        ),
    )

    def __repr__(self):
        return f"<OrganizationApiKey(id={self.id}, org_id={self.organization_id}, provider={self.provider})>"


class ApiKey(Base):
    """A programmatic access key (``bgr_<env>_<kid>_<secret>``, migration 118).

    Only the SHA-256 of the peppered secret is stored (``key_hash``); the
    plain key is shown once at creation. ``key_prefix`` (``bgr_<env>_<kid>``)
    is the public lookup handle shown in lists.

    Two owner shapes (``ck_api_keys_owner_shape``):

    * ``owner_type='user'``: a personal key. ``user_id`` is the owner, the
      key acts as that user, ``organization_id``/``group_id``/``org_role``
      are NULL.
    * ``owner_type='org'``: an organization key. ``user_id`` is the key's
      own service-account user (``users.is_service_account``), which holds
      an ``OrganizationMembership`` with ``org_role`` (and a group
      membership when ``group_id`` is set), so the key passes the ordinary
      membership checks and nothing more.

    ``scopes`` narrows what the key may call (``app/core/scopes.py``);
    ``project_ids`` (NULL = every project the principal can see) narrows
    which projects it sees. Revocation is a soft state (``revoked_at``) so
    usage history keeps its key reference.
    """

    __tablename__ = "api_keys"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String(120), nullable=False)
    key_prefix = Column(String(32), nullable=False)
    key_hash = Column(String(64), nullable=False)
    hash_version = Column(sa.SmallInteger, nullable=False, default=1, server_default="1")
    owner_type = Column(String(8), nullable=False)
    user_id = Column(
        String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    organization_id = Column(
        String,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    # Composite FK with organization_id (see __table_args__).
    group_id = Column(String, nullable=True)
    org_role = Column(SQLEnum(OrganizationRole), nullable=True)
    scopes = Column(JSONB, nullable=False, default=list, server_default=text("'[]'"))
    project_ids = Column(JSONB, nullable=True)
    environment = Column(String(8), nullable=False, default="live", server_default="live")
    expires_at = Column(DateTime(timezone=True), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    revoked_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    revoke_reason = Column(Text, nullable=True)
    last_used_at = Column(DateTime(timezone=True), nullable=True)
    last_used_ip = Column(String(64), nullable=True)
    rate_limit_per_minute = Column(Integer, nullable=True)
    rate_limit_per_day = Column(Integer, nullable=True)
    created_by = Column(String, ForeignKey("users.id"), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        sa.UniqueConstraint("key_prefix", name="uq_api_keys_key_prefix"),
        sa.CheckConstraint("owner_type IN ('user', 'org')", name="ck_api_keys_owner_type"),
        sa.CheckConstraint("environment IN ('live', 'test')", name="ck_api_keys_environment"),
        sa.CheckConstraint(
            "(owner_type = 'user' AND organization_id IS NULL AND group_id IS NULL"
            " AND org_role IS NULL)"
            " OR (owner_type = 'org' AND organization_id IS NOT NULL"
            " AND org_role IS NOT NULL)",
            name="ck_api_keys_owner_shape",
        ),
        # A key's group must belong to the key's org; group keys die with
        # their group (the application revokes them first so the service
        # account is deactivated too).
        sa.ForeignKeyConstraint(
            ["organization_id", "group_id"],
            ["organization_groups.organization_id", "organization_groups.id"],
            name="fk_api_keys_group_scope",
            ondelete="CASCADE",
        ),
        sa.Index(
            "ix_api_keys_org_active",
            "organization_id",
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    def __repr__(self):
        return f"<ApiKey(id={self.id}, prefix={self.key_prefix}, owner_type={self.owner_type})>"


class ApiKeyUsageEvent(Base):
    """One request made with an access key under ``/api/v1`` (migration 118).

    Written in batches by ``services/api/services/api_usage_writer.py``,
    pruned after ``API_USAGE_RETENTION_DAYS`` by the
    ``tasks.cleanup_api_key_usage_events`` beat task. ``route`` is the path
    template (``/api/v1/projects/{project_id}``), never the raw path, and no
    request or response body is stored. ``key_prefix`` and
    ``organization_id`` are denormalised (no FK) so the history survives a
    deleted key or org for its retention window.
    """

    __tablename__ = "api_key_usage_events"

    id = Column(BigInteger, sa.Identity(always=False), primary_key=True)
    api_key_id = Column(
        String, ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True
    )
    key_prefix = Column(String(32), nullable=False)
    organization_id = Column(String, nullable=True)
    user_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    request_id = Column(String(64), nullable=True)
    method = Column(String(8), nullable=True)
    route = Column(String(200), nullable=True)
    project_id = Column(String, nullable=True)
    status_code = Column(sa.SmallInteger, nullable=True)
    duration_ms = Column(Integer, nullable=True)
    scope_used = Column(String(64), nullable=True)
    ip_address = Column(String(64), nullable=True)
    user_agent = Column(String(256), nullable=True)
    request_bytes = Column(Integer, nullable=True)
    response_bytes = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        sa.Index(
            "ix_api_key_usage_events_key_created",
            "api_key_id",
            sa.text("created_at DESC"),
        ),
        sa.Index(
            "ix_api_key_usage_events_org_created",
            "organization_id",
            sa.text("created_at DESC"),
        ),
        sa.Index(
            "ix_api_key_usage_events_created_brin",
            "created_at",
            postgresql_using="brin",
        ),
    )


class OrgStorageConnection(Base):
    """Org-level S3-compatible storage connection for cloud imports.

    Read-only credentials to a customer-owned bucket (AWS S3, self-hosted
    MinIO, ...) so org members can browse and import files server-side
    instead of round-tripping them through the browser. Credentials are
    Fernet-encrypted via the same shared ``encryption_service`` path as
    :class:`OrganizationApiKey`. ``endpoint_url`` NULL means the AWS default
    endpoint; ``prefix`` jails all listing/download operations to a sub-tree
    of the bucket. The proprietary-free service half lives in
    ``services/shared/org_storage_connection_service.py``.
    """

    __tablename__ = "org_storage_connections"

    id = Column(String, primary_key=True)  # uuid4
    organization_id = Column(
        String, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name = Column(String(255), nullable=False)
    endpoint_url = Column(String, nullable=True)  # NULL => AWS default endpoint
    bucket = Column(String, nullable=False)
    prefix = Column(String, nullable=False, server_default="")
    region = Column(String, nullable=True)
    use_ssl = Column(Boolean, nullable=False, server_default=text("true"))
    encrypted_access_key = Column(Text, nullable=False)
    encrypted_secret_key = Column(Text, nullable=False)
    created_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Relationships
    organization = relationship("Organization")

    __table_args__ = (
        sa.UniqueConstraint(
            "organization_id", "name", name="uq_org_storage_connection_name"
        ),
    )

    def __repr__(self):
        return (
            f"<OrgStorageConnection(id={self.id}, org_id={self.organization_id}, "
            f"name={self.name}, bucket={self.bucket})>"
        )


class ToolProvider(Base):
    """A content provider for an exam tool kind (migration 127).

    BenGER calls providers server-side and renders their content itself, so
    exam pages never contact a provider (Safe Exam Browser URL filters stay
    untouched). ``kinds`` lists the tool kinds served (first: ``law_texts``).
    Built-in providers (``is_builtin``) run inside BenGER and need no
    ``base_url``; external ones implement the BenGER Tool Provider API at
    ``base_url``. Persistence only: the provider logic lives in the extended
    edition.
    """

    __tablename__ = "tool_providers"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    slug = Column(String(64), nullable=False, unique=True)
    name = Column(String(255), nullable=False)
    kinds = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"), default=list)
    base_url = Column(String(500), nullable=True)
    status = Column(String(16), nullable=False, server_default="active", default="active")
    is_builtin = Column(Boolean, nullable=False, server_default=sa.false(), default=False)
    contact = Column(String(255), nullable=True)
    # Student linking: OAuth 2.0 client settings; the client
    # secret is Fernet-encrypted and never returned.
    supports_student_links = Column(
        Boolean, nullable=False, server_default=sa.false(), default=False
    )
    oauth_client_id = Column(String(255), nullable=True)
    encrypted_oauth_client_secret = Column(Text, nullable=True)
    oauth_authorize_url = Column(String(500), nullable=True)
    oauth_token_url = Column(String(500), nullable=True)
    oauth_revoke_url = Column(String(500), nullable=True)
    oauth_scopes = Column(String(500), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        CheckConstraint(
            "is_builtin OR base_url IS NOT NULL",
            name="ck_tool_providers_external_has_base_url",
        ),
    )

    def __repr__(self):
        return f"<ToolProvider(slug={self.slug}, kinds={self.kinds})>"


class OrgToolProviderConnection(Base):
    """An organization's access to a tool provider (migration 127).

    ``encrypted_credential`` is the credential the provider issued to the
    organization, Fernet-encrypted via ``encryption_service`` like
    :class:`OrgStorageConnection`; it is never returned by an API. NULL for
    providers that need none (built-in ones).
    """

    __tablename__ = "org_tool_provider_connections"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    organization_id = Column(
        String, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider_id = Column(
        String, ForeignKey("tool_providers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    encrypted_credential = Column(Text, nullable=True)
    status = Column(String(16), nullable=False, server_default="active", default="active")
    created_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    # Latest content sync.
    last_sync_started_at = Column(DateTime(timezone=True), nullable=True)
    last_sync_finished_at = Column(DateTime(timezone=True), nullable=True)
    last_sync_status = Column(String(32), nullable=True)
    last_sync_error = Column(String(500), nullable=True)
    last_success_at = Column(DateTime(timezone=True), nullable=True)

    organization = relationship("Organization")
    provider = relationship("ToolProvider")

    __table_args__ = (
        UniqueConstraint(
            "organization_id", "provider_id", name="uq_org_tool_provider_connection"
        ),
    )


class UserToolProviderLink(Base):
    """A user's own account at a tool provider (migration 127).

    Created when a student links their account (OAuth 2.0 authorization code
    + PKCE). Tokens are Fernet-encrypted via ``encryption_service`` and never
    returned by an API; ``account_label`` is shown to that user only. The
    ``last_sync_*`` columns describe the latest content sync (at linking,
    nightly, or on "sync now"; never during an exam).
    """

    __tablename__ = "user_tool_provider_links"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    provider_id = Column(
        String, ForeignKey("tool_providers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    encrypted_refresh_token = Column(Text, nullable=True)
    encrypted_access_token = Column(Text, nullable=True)
    access_expires_at = Column(DateTime(timezone=True), nullable=True)
    account_label = Column(String(255), nullable=True)
    status = Column(String(16), nullable=False, server_default="active", default="active")
    linked_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_sync_started_at = Column(DateTime(timezone=True), nullable=True)
    last_sync_finished_at = Column(DateTime(timezone=True), nullable=True)
    last_sync_status = Column(String(32), nullable=True)
    last_sync_error = Column(String(500), nullable=True)
    last_success_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    provider = relationship("ToolProvider")

    __table_args__ = (
        UniqueConstraint("user_id", "provider_id", name="uq_user_tool_provider_link"),
    )


class ToolBundle(Base):
    """One code (law texts) or work (commentary) of a provider in one version
    (migration 127).

    Deduplicated by ``content_hash`` (sha256 of the canonical JSON), so many
    users holding the same version share one row. ``toc`` is the table of
    contents tree; the items live in :class:`ToolBundleItem`.
    ``last_referenced_at`` drives garbage collection of unreferenced bundles.
    """

    __tablename__ = "tool_bundles"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    provider_slug = Column(String(64), nullable=False)
    kind = Column(String(32), nullable=False)
    code = Column(String(64), nullable=False)
    content_hash = Column(String(64), nullable=False)
    title = Column(Text, nullable=True)
    as_of = Column(String(32), nullable=True)
    toc = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"), default=list)
    item_count = Column(Integer, nullable=False, server_default="0", default=0)
    size_bytes = Column(BigInteger, nullable=False, server_default="0", default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    last_referenced_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "provider_slug", "kind", "code", "content_hash", name="uq_tool_bundle_version"
        ),
        Index("ix_tool_bundles_provider_kind_code", "provider_slug", "kind", "code"),
    )


class ToolBundleItem(Base):
    """One norm or commentary entry of a :class:`ToolBundle` (migration 127).

    ``blocks`` holds the structured content (never HTML), ``plain_text`` the
    same as text for search (GIN full-text index created by the migration),
    ``refs`` the norms a commentary entry comments.
    """

    __tablename__ = "tool_bundle_items"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    bundle_id = Column(String, ForeignKey("tool_bundles.id", ondelete="CASCADE"), nullable=False)
    item_id = Column(String(128), nullable=False)
    label = Column(String(255), nullable=False)
    title = Column(Text, nullable=True)
    blocks = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"), default=list)
    refs = Column(JSONB, nullable=False, server_default=text("'[]'::jsonb"), default=list)
    plain_text = Column(Text, nullable=False, server_default="", default="")
    ordinal = Column(Integer, nullable=False, server_default="0", default=0)
    previous_id = Column(String(128), nullable=True)
    next_id = Column(String(128), nullable=True)

    __table_args__ = (
        UniqueConstraint("bundle_id", "item_id", name="uq_tool_bundle_item"),
        Index("ix_tool_bundle_items_order", "bundle_id", "ordinal"),
    )


class ToolEntitlement(Base):
    """Which bundle an owner currently holds per kind and code (migration 127).

    Exactly one owner: a user's link, an organization's connection, or a
    built-in provider (``builtin_provider_slug``). ``version``/``etag`` are
    the provider's markers so an unchanged bundle is not downloaded again.
    """

    __tablename__ = "tool_entitlements"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    link_id = Column(
        String,
        ForeignKey("user_tool_provider_links.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    org_connection_id = Column(
        String,
        ForeignKey("org_tool_provider_connections.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    builtin_provider_slug = Column(String(64), nullable=True)
    kind = Column(String(32), nullable=False)
    code = Column(String(64), nullable=False)
    bundle_id = Column(
        String, ForeignKey("tool_bundles.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    version = Column(String(256), nullable=True)
    etag = Column(String(256), nullable=True)
    synced_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint(
            "(link_id IS NOT NULL)::int + (org_connection_id IS NOT NULL)::int"
            " + (builtin_provider_slug IS NOT NULL)::int = 1",
            name="ck_tool_entitlements_one_owner",
        ),
        UniqueConstraint("link_id", "kind", "code", name="uq_tool_entitlement_link"),
        UniqueConstraint("org_connection_id", "kind", "code", name="uq_tool_entitlement_org"),
        UniqueConstraint(
            "builtin_provider_slug", "kind", "code", name="uq_tool_entitlement_builtin"
        ),
    )


class ExamToolPin(Base):
    """The bundle a writer saw for a kind and code in a project (migration 127).

    Set on the writer's first read of that content in the project and kept
    until the attempt ends (``released_at``), so synced content never changes
    under a running exam and graders can see which version the writer had.
    ``source_mode`` is ``student``, ``org`` or ``builtin``.
    """

    __tablename__ = "exam_tool_pins"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id = Column(
        String, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    kind = Column(String(32), nullable=False)
    code = Column(String(64), nullable=False)
    provider_slug = Column(String(64), nullable=False)
    bundle_id = Column(
        String, ForeignKey("tool_bundles.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    source_mode = Column(String(16), nullable=False)
    pinned_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    released_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        UniqueConstraint("project_id", "user_id", "kind", "code", name="uq_exam_tool_pin"),
    )


class StudentSubscription(Base):
    """A student's paid subscription for AI exam grading (Vertretbar).

    Persistence only — the proprietary subscription state machine, Stripe
    orchestration and metering live in ``benger_extended``. One row per user
    (a user has at most one subscription). ``status`` is provider-agnostic so a
    Merchant-of-Record could replace Stripe without a schema change.
    """

    __tablename__ = "student_subscriptions"

    id = Column(String, primary_key=True)
    user_id = Column(
        String,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    provider = Column(String, nullable=False, default="stripe")
    provider_customer_id = Column(String, nullable=True, index=True)
    provider_subscription_id = Column(String, nullable=True, index=True)
    # The metered subscription-item id usage records are reported against.
    provider_metered_item_id = Column(String, nullable=True)
    # incomplete | trialing | active | past_due | canceled | unpaid
    status = Column(String, nullable=False, default="incomplete")
    base_price_cents = Column(Integer, nullable=False, default=500)
    per_grading_price_cents = Column(Integer, nullable=False, default=100)
    currency = Column(String(3), nullable=False, default="eur")
    current_period_start = Column(DateTime(timezone=True), nullable=True)
    current_period_end = Column(DateTime(timezone=True), nullable=True)
    cancel_at_period_end = Column(Boolean, nullable=False, default=False)
    canceled_at = Column(DateTime(timezone=True), nullable=True)
    # Raw provider snapshot for debugging / reconciliation.
    provider_metadata = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    def __repr__(self):
        return f"<StudentSubscription(id={self.id}, user_id={self.user_id}, status={self.status})>"


class GradingUsageEvent(Base):
    """Authoritative metered ledger of billable exam gradings (Vertretbar).

    Drives bill export, Stripe usage reconciliation and free-trial counting.
    Persistence only — the metering decisions live in ``benger_extended``.
    ``evaluation_run_id`` is unique so a re-dispatched / re-polled grading can
    never be double-billed.
    """

    __tablename__ = "grading_usage_events"

    id = Column(String, primary_key=True)
    user_id = Column(
        String,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    subscription_id = Column(
        String,
        ForeignKey("student_subscriptions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    project_id = Column(
        String,
        ForeignKey("projects.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Idempotency key — the eval_record_id minted at dispatch time.
    evaluation_run_id = Column(String, nullable=True, unique=True)
    event_type = Column(String, nullable=False, default="exam_grading")
    quantity = Column(Integer, nullable=False, default=1)
    unit_price_cents = Column(Integer, nullable=False, default=100)
    currency = Column(String(3), nullable=False, default="eur")
    # pending | billable | reported | void | free | included
    status = Column(String, nullable=False, default="pending")
    provider_usage_record_id = Column(String, nullable=True)
    # Audit: which pricing tier ('free' | 'subscriber') and judge model
    # actually priced/graded this event.
    tier = Column(String, nullable=True)
    judge_model = Column(String, nullable=True)
    # Monday (Europe/Berlin local date) whose weekly free slot this event
    # consumed; NULL otherwise. The unique index below makes the weekly claim
    # race-safe (NULLs never collide), and voiding a failed grading clears it
    # to release the slot.
    free_week_start = Column(sa.Date, nullable=True)
    occurred_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    reported_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        Index("ix_grading_usage_events_user_occurred", "user_id", "occurred_at"),
        Index(
            "uq_grading_usage_weekly_free", "user_id", "free_week_start", unique=True
        ),
    )

    def __repr__(self):
        return f"<GradingUsageEvent(id={self.id}, user_id={self.user_id}, status={self.status})>"


class VendorAccount(Base):
    """A vendor's marketplace selling account (Stripe Connect).

    A vendor is an existing :class:`Organization` flagged for selling. The row
    is created by a platform superadmin (row existence == approval); only then
    may the org's admins run Stripe Connect onboarding and publish paid
    listings. Persistence only — the Connect orchestration (account links,
    charges) lives in ``benger_extended``. ``charges_enabled`` (set from the
    Stripe ``account.updated`` webhook) is the gate for publishing/selling.
    """

    __tablename__ = "vendor_accounts"

    id = Column(String, primary_key=True)
    organization_id = Column(
        String,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    # Superadmin approval provenance (the row existing at all == approved).
    approved_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    approved_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)

    provider = Column(String, nullable=False, default="stripe")
    stripe_account_id = Column(String, nullable=True, index=True)
    charges_enabled = Column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    payouts_enabled = Column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    details_submitted = Column(
        Boolean, nullable=False, default=False, server_default="false"
    )
    # pending | active | restricted
    onboarding_status = Column(
        String, nullable=False, default="pending", server_default="pending"
    )
    # Per-vendor platform-fee override (basis points); NULL = use global default.
    platform_fee_bps = Column(Integer, nullable=True)
    # Raw provider snapshot for debugging / reconciliation.
    provider_metadata = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    organization = relationship("Organization")
    approver = relationship("User", foreign_keys=[approved_by])

    def __repr__(self):
        return (
            f"<VendorAccount(id={self.id}, org_id={self.organization_id}, "
            f"charges_enabled={self.charges_enabled})>"
        )


class MarketplaceOrder(Base):
    """A student's one-time purchase of a vendor marketplace item.

    Authoritative payment record for a Stripe Connect destination charge: the
    buyer pays the vendor's price, ``platform_fee_cents`` is the platform's cut,
    and the remainder transfers to the vendor's connected account. Persistence
    only — the Connect checkout/webhook orchestration lives in
    ``benger_extended``. ``stripe_checkout_session_id`` is unique so a replayed
    ``checkout.session.completed`` webhook can never double-fulfil.
    """

    __tablename__ = "marketplace_orders"

    id = Column(String, primary_key=True)
    buyer_user_id = Column(
        String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # SET NULL snapshots so the order survives listing/project/org deletion.
    listing_id = Column(
        String, ForeignKey("marketplace_listings.id", ondelete="SET NULL"), nullable=True
    )
    project_id = Column(
        String, ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    vendor_org_id = Column(
        String, ForeignKey("organizations.id", ondelete="SET NULL"), nullable=True
    )
    # exam_access (one-time access purchase) | human_grading (HG credit add-on).
    product_type = Column(
        String, nullable=False, default="exam_access", server_default="exam_access"
    )
    amount_cents = Column(Integer, nullable=False)
    currency = Column(String(3), nullable=False, default="eur")
    platform_fee_cents = Column(Integer, nullable=False, default=0)
    vendor_stripe_account_id = Column(String, nullable=True)
    # Webhook idempotency key.
    stripe_checkout_session_id = Column(String, nullable=True, unique=True)
    stripe_payment_intent_id = Column(String, nullable=True, index=True)
    # pending | paid | failed | refunded
    status = Column(String, nullable=False, default="pending", server_default="pending")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    paid_at = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    buyer = relationship("User", foreign_keys=[buyer_user_id])

    def __repr__(self):
        return (
            f"<MarketplaceOrder(id={self.id}, buyer={self.buyer_user_id}, "
            f"status={self.status})>"
        )


# ===================================================================
# LTI 1.3 (Moodle, ILIAS and OpenOlat integration) Models
# ===================================================================
# Persistence for the LTI 1.3 integration (Moodle, ILIAS, OpenOlat). The schema is
# platform-owned (split rule: ALL DB tables live in benger-platform);
# the proprietary protocol logic — OIDC third-party login, id_token
# validation, deep linking, AGS grade passback — lives in
# ``benger_extended`` and only reads/writes these tables.


class LtiPlatformRegistration(Base):
    """A registered LTI 1.3 platform (one LMS installation) for an organization.

    The tool-side half of an LTI 1.3 registration: one row per
    ``(issuer, client_id)`` pair, carrying the platform's OIDC/JWKS endpoints
    plus per-tenant policy knobs (``link_existing_users_by_email``,
    ``instructor_org_role``, ``student_org_role``). Persistence only — the
    login/launch flow that consumes these values lives in ``benger_extended``.
    ``status='disabled'`` blocks launches without losing the wiring.
    """

    __tablename__ = "lti_platform_registrations"

    id = Column(String, primary_key=True)
    # RESTRICT: deleting an org with live LMS wiring must be an explicit,
    # two-step act — silently cascading a tenant's Moodle integration away
    # (and with it every resource/user link below) would be surprising.
    organization_id = Column(
        String,
        ForeignKey("organizations.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    name = Column(String(200), nullable=False)
    issuer = Column(String(500), nullable=False)
    client_id = Column(String(255), nullable=False)
    auth_login_url = Column(String(500), nullable=False)
    auth_token_url = Column(String(500), nullable=False)
    jwks_uri = Column(String(500), nullable=False)
    # Policy: link an LTI identity to an existing BenGER account by verified
    # email match (else always provision a fresh account).
    link_existing_users_by_email = Column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    # contributor | org_admin | none — org role granted to LMS instructors.
    instructor_org_role = Column(
        String(32), nullable=False, default="contributor", server_default="contributor"
    )
    # annotator | none — org role granted to LMS learners on launch.
    student_org_role = Column(
        String(32), nullable=False, default="annotator", server_default="annotator"
    )
    # Optional group scope (org → group → user layer): a group-scoped
    # registration provisions launched users INTO that group and links
    # launched projects with the group's visibility — a chair's Moodle
    # never leaks into the rest of the university org. NULL = org-wide
    # (pre-groups behavior). Composite FK (see __table_args__) keeps the
    # group inside the registration's org; deliberately NO ondelete so a
    # group with live LMS wiring cannot be deleted (mirrors the org-level
    # RESTRICT above — the groups router 409s first).
    group_id = Column(String, nullable=True, index=True)
    # active | disabled
    status = Column(
        String(16), nullable=False, default="active", server_default="active", index=True
    )
    # Advisory LMS-vendor tag: 'moodle' | 'ilias' | 'openolat' | NULL
    # (generic). Drives admin-UI presets/warnings, diagnostics and the
    # extended edition's per-LMS capability table (which LMS lets the tool
    # manage line items or keeps a score comment); launches never branch on it.
    lms_family = Column(String(16), nullable=True)
    # Public host the connection's tool URLs use: 'student_locked' | 'main'
    # (base URLs resolved from the environment by shared/public_hosts.py).
    tool_host = Column(
        String(16),
        nullable=False,
        default="student_locked",
        server_default="student_locked",
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    deployments = relationship(
        "LtiDeployment",
        back_populates="registration",
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        UniqueConstraint("issuer", "client_id", name="uq_lti_registration_issuer_client"),
        Index("ix_lti_platform_registrations_issuer", "issuer"),
        CheckConstraint(
            "lms_family IN ('moodle', 'ilias', 'openolat')",
            name="ck_lti_platform_registrations_lms_family",
        ),
        CheckConstraint(
            "tool_host IN ('student_locked', 'main')",
            name="ck_lti_platform_registrations_tool_host",
        ),
        sa.ForeignKeyConstraint(
            ["organization_id", "group_id"],
            ["organization_groups.organization_id", "organization_groups.id"],
            name="fk_lti_platform_registrations_group_scope",
        ),
    )

    def __repr__(self):
        return (
            f"<LtiPlatformRegistration(id={self.id}, issuer={self.issuer}, "
            f"client_id={self.client_id}, status={self.status})>"
        )


class LtiDeployment(Base):
    """A deployment id under a registered LTI platform.

    Moodle mints one ``deployment_id`` per tool deployment (typically one per
    site). Launches are only accepted for known, active deployments of the
    registration — unknown deployment ids are rejected by the extended
    launch validator.
    """

    __tablename__ = "lti_deployments"

    id = Column(String, primary_key=True)
    registration_id = Column(
        String,
        ForeignKey("lti_platform_registrations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    deployment_id = Column(String(255), nullable=False)
    # active | disabled
    status = Column(String(16), nullable=False, default="active", server_default="active")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    registration = relationship("LtiPlatformRegistration", back_populates="deployments")

    __table_args__ = (
        UniqueConstraint("registration_id", "deployment_id", name="uq_lti_deployment"),
    )

    def __repr__(self):
        return (
            f"<LtiDeployment(id={self.id}, registration_id={self.registration_id}, "
            f"deployment_id={self.deployment_id})>"
        )


class LtiResourceLink(Base):
    """A placed LTI resource link (one Moodle activity) mapped to a project.

    Upserted at launch / deep-linking time by the extended layer. ``project_id``
    is the BenGER exam the activity opens (SET NULL keeps the row as an
    audit/config record if the project is deleted). The AGS fields
    (``lineitem_url`` / ``lineitems_url`` / ``ags_scopes``) cache the grade
    passback endpoints and scopes advertised in the launch claims;
    ``sync_ai_grades`` is the per-activity opt-out for automatic score sync.
    ``ai_lineitem_*`` track the separate AI grade column the tool creates
    where the LMS allows column management.

    ``grade_scope`` says what the activity's grade is: ``'exam'`` (legacy
    whole-exam link, only valid while the exam has exactly one task),
    ``'task'`` (the grade of ``task_id``, one task of a Klausurensammlung per
    activity) or ``'collection'`` (one gradebook column per task, kept in
    ``lti_task_lineitems``; ``task_id`` stays NULL). ``task_id`` is SET NULL
    when the task is deleted; a ``'task'`` link with NULL ``task_id`` has lost
    its task, which is why no constraint ties the scope to ``task_id``.
    """

    __tablename__ = "lti_resource_links"

    id = Column(String, primary_key=True)
    registration_id = Column(
        String,
        ForeignKey("lti_platform_registrations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    deployment_id = Column(String(255), nullable=False)
    resource_link_id = Column(String(255), nullable=False)
    project_id = Column(
        String, ForeignKey("projects.id", ondelete="SET NULL"), nullable=True
    )
    task_id = Column(
        String, ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )
    # exam | task | collection
    grade_scope = Column(
        String(16), nullable=False, default="exam", server_default="exam"
    )
    context_id = Column(String(255), nullable=True)
    context_title = Column(String(500), nullable=True)
    resource_title = Column(String(500), nullable=True)
    lineitem_url = Column(Text, nullable=True)
    lineitems_url = Column(Text, nullable=True)
    ags_scopes = Column(JSON, nullable=True)
    # NRPS 2.0 membership URL from the launch claim
    # (``namesroleservice.context_memberships_url``); the roster is read live
    # from it and never stored.
    context_memberships_url = Column(Text, nullable=True)
    sync_ai_grades = Column(Boolean, nullable=False, default=True, server_default="true")
    linked_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    linked_at = Column(DateTime(timezone=True), nullable=True)
    # The tool-created AI grade column: its line-item URL, its state
    # ('ready' | 'unavailable' | 'error' | 'deleted'; NULL = not tried yet)
    # and the reason for the last non-ready state.
    ai_lineitem_url = Column(Text, nullable=True)
    ai_lineitem_status = Column(String(16), nullable=True)
    ai_lineitem_error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint(
            "registration_id",
            "deployment_id",
            "resource_link_id",
            name="uq_lti_resource_link",
        ),
        Index("ix_lti_resource_links_project", "project_id"),
        Index("ix_lti_resource_links_task", "task_id"),
        CheckConstraint(
            "ai_lineitem_status IN ('ready', 'unavailable', 'error', 'deleted')",
            name="ck_lti_resource_links_ai_lineitem_status",
        ),
        CheckConstraint(
            "grade_scope IN ('exam', 'task', 'collection')",
            name="ck_lti_resource_links_grade_scope",
        ),
    )

    def __repr__(self):
        return (
            f"<LtiResourceLink(id={self.id}, resource_link_id={self.resource_link_id}, "
            f"project_id={self.project_id})>"
        )


class LtiUserLink(Base):
    """Mapping from an LTI platform identity (``sub``) to a BenGER user.

    ``link_method`` records how the identity reached the account:
    ``provisioned`` (the launch created it), ``login_proof`` /
    ``email_proof`` (linked to an existing account after proof) or
    ``legacy_email`` (linked by the former automatic email match); NULL is
    treated as "not provisioned". ``claims`` caches a minimized ``{name,
    email, roles, role}`` snapshot from the last launch (data minimization:
    never the full id_token) plus the tool's own ``group_grant`` record
    (``{group_id, admin}``: the group a launch added the account to, and
    whether it made the account group admin there), which lets a group
    removal or demotion stick. The consent fields record the GDPR consent
    (and the research-use consent) given for this connection.
    ``unlinked_at`` is the tombstone of an admin unlink; the tombstone keeps
    only ``group_grant`` of the claims. CASCADE on ``user_id``:
    right-to-erasure removes the link. CASCADE on ``registration_id``:
    deleting a connection removes its links, so ``users.lms_provisioned_at``
    is what keeps a kept account recognizable as an LMS account.
    """

    __tablename__ = "lti_user_links"

    id = Column(String, primary_key=True)
    registration_id = Column(
        String,
        ForeignKey("lti_platform_registrations.id", ondelete="CASCADE"),
        nullable=False,
    )
    sub = Column(String(255), nullable=False)
    user_id = Column(
        String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Minimized {name, email, roles, role} cache from the last launch, plus
    # the tool's group_grant record (kept on unlink).
    claims = Column(JSON, nullable=True)
    consent_at = Column(DateTime(timezone=True), nullable=True)
    consent_version = Column(String(32), nullable=True)
    research_consent_at = Column(DateTime(timezone=True), nullable=True)
    # provisioned | login_proof | email_proof | legacy_email (NULL = unknown)
    link_method = Column(String(16), nullable=True)
    unlinked_at = Column(DateTime(timezone=True), nullable=True)
    last_launch_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("registration_id", "sub", name="uq_lti_user_link"),
        CheckConstraint(
            "link_method IN ('provisioned', 'login_proof', 'email_proof', "
            "'legacy_email')",
            name="ck_lti_user_links_link_method",
        ),
    )

    def __repr__(self):
        return (
            f"<LtiUserLink(id={self.id}, registration_id={self.registration_id}, "
            f"user_id={self.user_id})>"
        )


class LtiGradeSync(Base):
    """Grade-passback outbox: one row per (resource link, student, column).

    ``kind`` names the LMS column: ``final`` (the activity's own column) or
    ``ai`` (the separate AI grade column). The AGS score-sync worker
    (``benger_extended``) upserts a row when a syncable grade appears and
    drives it pending → synced / failed with bounded retries (``attempts`` /
    ``next_retry_at``); ``idle`` (nothing to send) and ``skipped`` (column not
    available) are terminal too. ``last_synced_hash`` dedupes — an unchanged
    score is never re-sent to the LMS; ``last_checked_at`` records the last
    comparison and ``last_synced_source`` which grade (human or AI) was sent.
    ``ix_lti_grade_syncs_due`` serves the worker's due-scan
    (``status='pending' AND next_retry_at <= now()``).

    ``task_id`` names the task whose column the row feeds on a collection
    link (one column per task); NULL is the activity's own column.
    ``uq_lti_grade_sync`` is ``UNIQUE NULLS NOT DISTINCT`` over (link, user,
    kind, task), so NULL counts as one value: an upsert targets it with
    ``on_conflict_do_*(constraint="uq_lti_grade_sync")``.
    """

    __tablename__ = "lti_grade_syncs"

    id = Column(String, primary_key=True)
    resource_link_id = Column(
        String,
        ForeignKey("lti_resource_links.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(
        String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    # final | ai
    kind = Column(String(16), nullable=False, default="final", server_default="final")
    task_id = Column(
        String, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=True
    )
    # pending | synced | failed | idle | skipped
    status = Column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    attempts = Column(Integer, nullable=False, default=0, server_default="0")
    next_retry_at = Column(DateTime(timezone=True), nullable=True)
    last_synced_at = Column(DateTime(timezone=True), nullable=True)
    last_synced_score = Column(Float, nullable=True)
    last_synced_hash = Column(String(64), nullable=True)
    # immediate | human — the ``model_id`` of the run whose grade the last
    # successful push carried (the AI grade comes from immediate runs).
    last_synced_source = Column(String(16), nullable=True)
    last_checked_at = Column(DateTime(timezone=True), nullable=True)
    # Claim lease for the grade push: set when a worker takes the row, so a
    # second worker skips it until the lease runs out.
    claimed_at = Column(DateTime(timezone=True), nullable=True)
    # The AGS timestamp of the last send attempt, reused on a resend so a
    # retry after an unknown outcome is an idempotent re-post, and the hash
    # of the payload that attempt carried.
    attempt_at = Column(DateTime(timezone=True), nullable=True)
    attempt_hash = Column(Text, nullable=True)
    source_task_evaluation_id = Column(
        String, ForeignKey("task_evaluations.id", ondelete="SET NULL"), nullable=True
    )
    last_error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint(
            "resource_link_id",
            "user_id",
            "kind",
            "task_id",
            name="uq_lti_grade_sync",
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_lti_grade_syncs_due", "status", "next_retry_at"),
        Index("ix_lti_grade_syncs_task", "task_id"),
        CheckConstraint("kind IN ('final', 'ai')", name="ck_lti_grade_syncs_kind"),
    )

    def __repr__(self):
        return (
            f"<LtiGradeSync(id={self.id}, resource_link_id={self.resource_link_id}, "
            f"user_id={self.user_id}, status={self.status})>"
        )


class LtiTaskLineitem(Base):
    """A tool-created gradebook column for one task of a collection link.

    One row per (resource link, task, kind): ``kind`` is ``final`` (the
    task's grade column) or ``ai`` (its AI grade column). ``lineitem_url`` is
    the AGS line item, ``status`` its state ('ready' | 'unavailable' |
    'error' | 'deleted'; NULL = not tried yet, same values as
    ``lti_resource_links.ai_lineitem_status``) and ``error`` the reason for
    the last non-ready state. CASCADE on both FKs: a deleted link or task
    drops its columns' records.
    """

    __tablename__ = "lti_task_lineitems"

    id = Column(String, primary_key=True)
    resource_link_id = Column(
        String,
        ForeignKey("lti_resource_links.id", ondelete="CASCADE"),
        nullable=False,
    )
    task_id = Column(
        String, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False
    )
    # final | ai
    kind = Column(String(16), nullable=False)
    lineitem_url = Column(Text, nullable=True)
    status = Column(String(16), nullable=True)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        UniqueConstraint(
            "resource_link_id", "task_id", "kind", name="uq_lti_task_lineitem"
        ),
        Index("ix_lti_task_lineitems_resource_link", "resource_link_id"),
        Index("ix_lti_task_lineitems_task", "task_id"),
        CheckConstraint("kind IN ('final', 'ai')", name="ck_lti_task_lineitems_kind"),
        CheckConstraint(
            "status IN ('ready', 'unavailable', 'error', 'deleted')",
            name="ck_lti_task_lineitems_status",
        ),
    )

    def __repr__(self):
        return (
            f"<LtiTaskLineitem(resource_link_id={self.resource_link_id}, "
            f"task_id={self.task_id}, kind={self.kind}, status={self.status})>"
        )


class LtiRegistrationInvite(Base):
    """A one-time, org-bound invite for LTI Dynamic Registration.

    An org admin (or a superadmin) mints an invite URL in BenGER; the
    university's LMS admin pastes it into the tool registration form and the
    LMS calls the tool's registration endpoint (served by
    ``benger_extended``), which validates the token and auto-creates the
    ``lti_platform_registrations`` row on the invite's ``tool_host``.
    Only the sha256 hex of the raw token is stored — the raw token appears
    exactly once, in the create response (API-key semantics). A used invite
    stays as an audit record (``used_at`` + ``resulting_registration_id``);
    a pending invite is revoked by hard delete.
    """

    __tablename__ = "lti_registration_invites"

    id = Column(String, primary_key=True)
    # CASCADE: invites are org-scoped ephemera/audit, not live LMS wiring —
    # unlike registrations (RESTRICT above) they must never block an org
    # deletion.
    organization_id = Column(
        String,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Optional group scope carried into the auto-created registration (a
    # chair's one-link Moodle onboarding). SET NULL: a deleted group
    # degrades the pending invite to org-wide (invites are ephemera). The
    # extended Dynamic Registration then only accepts the invite while its
    # creator (``created_by``) may still manage the whole organization, so a
    # group admin's invite never turns into an org-wide connection.
    group_id = Column(
        String,
        ForeignKey("organization_groups.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # sha256 hex digest of the raw invite token; the raw token is never stored.
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    created_by = Column(
        String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    used_at = Column(DateTime(timezone=True), nullable=True)
    resulting_registration_id = Column(
        String,
        ForeignKey("lti_platform_registrations.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Public host the resulting registration uses ('student_locked' | 'main').
    tool_host = Column(
        String(16),
        nullable=False,
        default="student_locked",
        server_default="student_locked",
    )

    __table_args__ = (
        CheckConstraint(
            "tool_host IN ('student_locked', 'main')",
            name="ck_lti_registration_invites_tool_host",
        ),
    )

    def __repr__(self):
        return (
            f"<LtiRegistrationInvite(id={self.id}, "
            f"organization_id={self.organization_id}, used_at={self.used_at})>"
        )


class LtiResourceLinkUser(Base):
    """Who took part in one LTI resource link (activity), and in which role.

    One row per (resource link, user), written only after the user consented
    for the connection. ``is_instructor`` is the course role of the latest
    launch on this link, so teacher access is scoped to the course instead of
    the whole connection. The rows hold ids and timestamps only; they stay
    when an account is anonymized so the activity view can still count the
    submission. CASCADE on both FKs.
    """

    __tablename__ = "lti_resource_link_users"

    id = Column(String, primary_key=True)
    resource_link_id = Column(
        String,
        ForeignKey("lti_resource_links.id", ondelete="CASCADE"),
        nullable=False,
    )
    user_id = Column(
        String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    is_instructor = Column(Boolean, nullable=False, default=False, server_default="false")
    first_launch_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    last_launch_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    resource_link = relationship("LtiResourceLink")
    user = relationship("User")

    __table_args__ = (
        UniqueConstraint(
            "resource_link_id", "user_id", name="uq_lti_resource_link_user"
        ),
    )

    def __repr__(self):
        return (
            f"<LtiResourceLinkUser(resource_link_id={self.resource_link_id}, "
            f"user_id={self.user_id}, is_instructor={self.is_instructor})>"
        )


class LtiAdminEvent(Base):
    """Audit trail of changes to an organization's LMS connections.

    One row per admin action (registration created / updated / deleted,
    deployment changes, invites, unlink, anonymize, retry) or Dynamic
    Registration completion. ``changes`` holds ``{field: {old, new}}`` diffs
    and ids only, never personal data or secrets. ``registration_name`` is a
    snapshot, so the entry stays readable after the registration is deleted
    (``registration_id`` is then NULL; the org feed
    ``GET /api/admin/lti/events`` still lists it). ``group_id`` is the group
    scope of the connection or invite the entry is about (NULL = org-wide);
    a row written with a registration and without a group gets the
    registration's group on insert. ``actor_kind`` is ``user``,
    ``dynamic_registration`` or ``lti_launch``.
    """

    __tablename__ = "lti_admin_events"

    id = Column(String, primary_key=True)
    organization_id = Column(
        String,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    registration_id = Column(
        String,
        ForeignKey("lti_platform_registrations.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    registration_name = Column(String(200), nullable=True)
    group_id = Column(
        String,
        ForeignKey("organization_groups.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    actor_user_id = Column(
        String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    actor_kind = Column(String(32), nullable=False, default="user", server_default="user")
    action = Column(String(48), nullable=False)
    changes = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    def __repr__(self):
        return (
            f"<LtiAdminEvent(id={self.id}, organization_id={self.organization_id}, "
            f"action={self.action})>"
        )


@sa_event.listens_for(LtiAdminEvent, "before_insert")
def _stamp_lti_admin_event_group(mapper, connection, target):
    """A row about a registration carries that registration's group scope
    unless the writer set one (every writer, including the extended ones,
    then scopes the org feed correctly)."""
    if target.group_id is not None or not target.registration_id:
        return
    target.group_id = connection.execute(
        sa.select(LtiPlatformRegistration.group_id).where(
            LtiPlatformRegistration.id == target.registration_id
        )
    ).scalar()


class Invitation(Base):
    """Organization invitation system for user onboarding"""

    __tablename__ = "invitations"

    id = Column(String, primary_key=True)
    organization_id = Column(String, ForeignKey("organizations.id"), nullable=False)
    email = Column(String, nullable=False)
    role = Column(SQLEnum(OrganizationRole), nullable=False)
    # Optional group scope: accepting also joins this group with
    # ``group_role`` (set iff group_id is set). SET NULL on group deletion
    # degrades the pending invite to a plain org invite.
    group_id = Column(
        String,
        ForeignKey("organization_groups.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    group_role = Column(SQLEnum(OrganizationRole), nullable=True)
    token = Column(String, unique=True, index=True, nullable=False)  # Secure invitation token
    invited_by = Column(String, ForeignKey("users.id"), nullable=False)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    accepted_at = Column(DateTime(timezone=True), nullable=True)
    accepted = Column(Boolean, default=False, nullable=False)
    pending_user_id = Column(
        String, ForeignKey("users.id"), nullable=True
    )  # User created via invitation signup (before email verification)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    # Invitation-mail delivery bookkeeping (migration 107). Before this the
    # only trace of a send was a worker log line plus a Celery result that
    # expires after a day, so an admin could not tell a delivered invite from
    # one whose worker died. Semantics:
    #   email_sent_at        set once SendGrid accepted the message. NULL means
    #                        no send was ever confirmed, NOT that it failed.
    #   email_last_attempt_at when a send was last attempted OR queued. The API
    #                        stamps it at queue time and the worker stamps it
    #                        again per attempt, so the resend guard still has a
    #                        clock when the worker is down.
    #   email_attempts       how many send attempts the worker started.
    #   email_last_error     last failure reason, cleared on a confirmed send.
    # Pre-migration rows keep NULL timestamps, which reads as unknown.
    email_sent_at = Column(DateTime(timezone=True), nullable=True)
    email_last_attempt_at = Column(DateTime(timezone=True), nullable=True)
    email_attempts = Column(Integer, default=0, server_default="0", nullable=False)
    email_last_error = Column(Text, nullable=True)

    # Relationships
    organization = relationship("Organization", back_populates="invitations")
    group = relationship("OrganizationGroup")
    inviter = relationship("User", back_populates="sent_invitations", foreign_keys=[invited_by])
    pending_user = relationship("User", foreign_keys=[pending_user_id])

    def __repr__(self):
        return f"<Invitation(id={self.id}, email={self.email}, org_id={self.organization_id}, role={self.role})>"


class InviteLink(Base):
    """A reusable invite link (and QR code) into an organization or a group.

    The sibling of :class:`Invitation` for people the inviter does not know
    by address: anyone holding the link joins until ``expires_at``, at most
    ``max_uses`` times (NULL = unlimited), unless it was revoked. Same target
    and role fields as ``Invitation`` (``role`` is the organization role a
    newcomer gets, ``group_id`` + ``group_role`` the optional group), so the
    shared membership helpers apply to both (``services/invite_links.py``).

    The raw token is a CSPRNG value of 256 bits. ``token_hash`` (sha256 hex)
    is the only lookup key; ``token_encrypted`` (Fernet, the platform
    ``ENCRYPTION_KEY``) lets the link's managers copy the link or show its QR
    code again later, while a database copy alone reveals no usable link.

    Links are never deleted by the API: a revoked or expired row stays as the
    record of who created and revoked it (``created_by`` / ``revoked_by``),
    and :class:`InviteLinkRedemption` rows record who joined through it.
    """

    __tablename__ = "invite_links"

    id = Column(String, primary_key=True)
    organization_id = Column(
        String, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # CASCADE, unlike Invitation.group_id (SET NULL): a group link must never
    # turn into a link into the whole organization when its group is deleted.
    group_id = Column(
        String,
        ForeignKey("organization_groups.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    role = Column(SQLEnum(OrganizationRole), nullable=False)
    group_role = Column(SQLEnum(OrganizationRole), nullable=True)
    label = Column(String(200), nullable=True)
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    token_encrypted = Column(Text, nullable=False)
    created_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    # Null: no expiry date, the link stays valid until revoked or used up.
    expires_at = Column(DateTime(timezone=True), nullable=True)
    max_uses = Column(Integer, nullable=True)
    # Joins plus sign-ups waiting for their email confirmation: a sign-up
    # takes its place when it is made, so max_uses can never be overshot by
    # confirmations arriving later.
    use_count = Column(Integer, nullable=False, default=0, server_default="0")
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    revoked_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # Optional short name people can type instead of the token
    # (``/join/<alias>``): opt-in, set by the link's managers, unique among
    # links that are not revoked (the partial index below). An expired or
    # used-up link keeps its alias until another link takes it over
    # (``invite_link_service.assign_alias``); a revoked one keeps it as a
    # record only.
    alias = Column(String(40), nullable=True)

    organization = relationship("Organization")
    group = relationship("OrganizationGroup")
    creator = relationship("User", foreign_keys=[created_by])
    redemptions = relationship(
        "InviteLinkRedemption",
        back_populates="invite_link",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    __table_args__ = (
        CheckConstraint(
            "(group_id IS NULL) = (group_role IS NULL)",
            name="ck_invite_links_group_role_with_group",
        ),
        CheckConstraint(
            "max_uses IS NULL OR max_uses >= 1", name="ck_invite_links_max_uses_positive"
        ),
        sa.Index(
            "uq_invite_links_alias_not_revoked",
            "alias",
            unique=True,
            postgresql_where=text("alias IS NOT NULL AND revoked_at IS NULL"),
        ),
    )

    def __repr__(self):
        return (
            f"<InviteLink(id={self.id}, org_id={self.organization_id}, "
            f"group_id={self.group_id}, role={self.role})>"
        )


class InviteLinkRedemption(Base):
    """Who joined (or signed up to join) through which invite link.

    One row per (link, person). ``status`` is ``joined`` once the
    memberships were granted, or ``pending`` for a new account that signed
    up through the link and has not confirmed its email address yet; the
    confirmation completes it (``joined_at``). A pending row whose link was
    revoked, or whose creator lost the right to invite, in the meantime ends
    as ``rejected`` instead.
    """

    __tablename__ = "invite_link_redemptions"

    id = Column(String, primary_key=True)
    invite_link_id = Column(
        String, ForeignKey("invite_links.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id = Column(
        String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status = Column(String(16), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    joined_at = Column(DateTime(timezone=True), nullable=True)

    invite_link = relationship("InviteLink", back_populates="redemptions")
    user = relationship("User")

    __table_args__ = (
        sa.UniqueConstraint("invite_link_id", "user_id", name="uq_invite_link_redemption"),
        CheckConstraint(
            "status IN ('pending', 'joined', 'rejected')",
            name="ck_invite_link_redemptions_status",
        ),
    )

    def __repr__(self):
        return (
            f"<InviteLinkRedemption(link_id={self.invite_link_id}, "
            f"user_id={self.user_id}, status={self.status})>"
        )


# ProjectType model removed - old task system cleanup


class EvaluationType(Base):
    """Evaluation type definitions stored in database"""

    __tablename__ = "evaluation_types"

    # e.g., "accuracy", "f1", "bleu"
    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)  # Human-readable name
    description = Column(Text, nullable=True)  # Description of the metric
    category = Column(String, nullable=False)  # e.g., "classification", "generation", "similarity"
    higher_is_better = Column(
        Boolean, default=True, nullable=False
    )  # Whether higher values are better
    value_range = Column(JSON, nullable=True)  # {"min": 0, "max": 1} or null for unbounded
    applicable_project_types = Column(
        JSON, nullable=False
    )  # List of task type IDs this metric applies to
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    def __repr__(self):
        return f"<EvaluationType(id={self.id}, name={self.name}, category={self.category})>"


# Project model removed - old task system cleanup


class UploadedData(Base):
    """Uploaded data files database model"""

    __tablename__ = "uploaded_data"

    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    original_filename = Column(String, nullable=False)
    file_path = Column(String, nullable=False)
    size = Column(Integer, nullable=False)  # File size in bytes
    # File format (pdf, docx, txt, etc.)
    format = Column(String, nullable=False)
    document_count = Column(Integer, default=1, nullable=False)  # Number of documents in the file
    description = Column(Text, nullable=True)
    task_id = Column(String, nullable=True)  # Associated task ID
    uploaded_by = Column(String, nullable=False)  # User ID who uploaded
    upload_date = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    # Object storage fields (matching migration)
    storage_key = Column(String, nullable=True)  # Object storage key/path
    storage_url = Column(Text, nullable=True)  # Presigned or direct storage URL
    file_hash = Column(String(64), nullable=True)  # File content hash for integrity
    cdn_url = Column(Text, nullable=True)  # CDN URL for faster access
    storage_type = Column(
        String(20), nullable=False, server_default="local"
    )  # 'local', 's3', 'minio'

    # Legacy fields (keeping for backward compatibility)
    storage_backend = Column(String, nullable=True, default="local")  # Legacy field
    file_metadata = Column(
        JSON, nullable=True
    )  # Additional file metadata (renamed from metadata to avoid SQLAlchemy conflict)
    file_format = Column(String, nullable=True)  # Extracted file format
    processed = Column(Boolean, default=False, nullable=False)

    def __repr__(self):
        return f"<UploadedData(id={self.id}, name={self.name}, format={self.format})>"


# SyntheticDataGeneration class removed - table dropped in migration fd4ae6788853
# Legacy feature that was never fully implemented


class ResponseGeneration(Base):
    """Response generation tracking database model"""

    __tablename__ = "response_generations"

    id = Column(String, primary_key=True)
    # Both cascade (migration 140): before that a project purge or a task
    # delete left the jobs and their generations behind without an owner.
    project_id = Column(
        String, ForeignKey("projects.id", ondelete="CASCADE"), nullable=True
    )  # Associated project ID
    task_id = Column(
        String, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=True
    )  # Associated task ID; NULL for a project-level job
    model_id = Column(String, nullable=False)  # Model used for generation
    config_id = Column(
        String,
        nullable=True,  # Made nullable for flexible generation
        # Configuration used (can be task_evaluation_config or generation_config ID)
    )
    structure_key = Column(String, nullable=True, index=True)  # Prompt structure key (Issue #762)
    status = Column(
        String, default="pending", nullable=False
    )  # pending, running, completed, failed
    # Number of responses generated
    responses_generated = Column(Integer, default=0, nullable=False)
    # Multi-run support (migration 041): one ResponseGeneration row fans out
    # into N child Generation rows, each with a unique run_index. The counters
    # let the worker tick progress and the UI render "3/5" badges.
    runs_requested = Column(Integer, nullable=False, server_default=text("1"))
    runs_completed = Column(Integer, nullable=False, server_default=text("0"))
    runs_failed = Column(Integer, nullable=False, server_default=text("0"))
    # Pause/resume/retry lifecycle (migration 063): the pause endpoint stamps
    # ``paused_at`` and the resume endpoint stamps ``resumed_at``; the retry
    # endpoint reads-then-increments ``retry_count`` on every re-dispatch.
    # Before migration 063 these were unmapped attribute writes/reads — the
    # retry read in particular raised AttributeError on a freshly-loaded row,
    # 500ing the retry endpoint on real data. (``runs_completed``/``runs_failed``
    # above are now DERIVED — the worker recomputes them from the child
    # Generation rows after each trial rather than incrementing, so they can't
    # drift or double-count under the fan-out.)
    paused_at = Column(DateTime(timezone=True), nullable=True)
    resumed_at = Column(DateTime(timezone=True), nullable=True)
    retry_count = Column(Integer, nullable=False, server_default=text("0"))
    # Dispatch epoch (migration 063): bumped on every re-dispatch (resume/retry)
    # so a re-dispatched trial gets a FRESH deterministic Celery id
    # ``{gen_id}:{run_idx}:{epoch}``. stop/pause/supersede revoke the CURRENT
    # epoch; resume/retry first revoke the prior epoch's survivors, then dispatch
    # the next epoch. Reusing the id across a revoke would make Celery's in-memory
    # revoked set (remembered ~3h per worker) silently DISCARD the re-dispatch —
    # so resume/retry would regenerate nothing. The epoch makes the new ids
    # un-revoked. See generation_revoke.py.
    dispatch_epoch = Column(Integer, default=0, nullable=False, server_default=text("0"))
    error_message = Column(Text, nullable=True)  # Error message if failed
    # Migration 189: what the provider reported for the call that failed the
    # job (a failed trial writes no generations row): finish_reason,
    # truncated, max_tokens, usage (token counts incl. reasoning_tokens and
    # cost_usd, None when the call reported none), reasoning_chars,
    # error_type, response_time_ms and run_index. None for a failure that
    # was no provider answer.
    failure_details = Column(JSON(none_as_null=True), nullable=True)
    # The reasoning that failed call returned without an answer (a model
    # that reasoned until max_tokens). Deferred: only the result view and
    # exports read it, never the generation grid.
    failure_reasoning = deferred(Column(Text, nullable=True))
    # Migration 189: every failed provider call of the job, append-only
    # (never reset by a retry): the failure_details record of each call
    # plus failed_at. Its usage and cost stay recorded after a retry
    # succeeds or a sibling trial fails later.
    failed_attempts = Column(JSON(none_as_null=True), nullable=True)
    # Generation result (actual generated content)
    result = Column(JSON, nullable=True)
    # Prompt used for generation
    prompt_used = Column(Text, nullable=True)
    # Parameters used for generation (temperature, max_tokens, etc.)
    parameters = Column(JSON, nullable=True)
    # Additional generation metadata
    generation_metadata = Column(JSON, nullable=True)
    # User who started the generation
    created_by = Column(String, nullable=False)
    # Organization context for key resolution (Issue #1180)
    organization_id = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    # Relationships
    # task relationship removed - old task system cleanup
    # Note: config_id can reference either ProjectEvaluationConfig or GenerationConfig
    # No direct relationship defined due to polymorphic nature

    def __repr__(self):
        return f"<ResponseGeneration(id={self.id}, task_id={self.task_id}, model_id={self.model_id}, status={self.status})>"


class ContentBlob(Base):
    """A long text stored once and referenced by the rows that repeat it
    (content_blobs.py, migration 209): the exact body under the SHA-256 of
    its UTF-8 bytes. Never updated; deleted by ``content_blobs.sweep_orphans``
    once no row references it."""

    __tablename__ = "content_blobs"
    __table_args__ = (
        CheckConstraint(content_blobs.SHA_OF_BODY_CHECK, name="ck_content_blobs_sha256_of_body"),
    )

    sha256 = Column(String(64), primary_key=True)
    body = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    def __repr__(self):
        return f"<ContentBlob(sha256={self.sha256})>"


class Generation(Base):
    """Individual LLM generated response content database model"""

    __tablename__ = "generations"
    __table_args__ = (
        # Migration 041: at most one Generation per (parent ResponseGeneration,
        # run_index). Idempotency for Celery redelivery of the same trial.
        Index(
            "uq_generations_parent_run_index",
            "generation_id",
            "run_index",
            unique=True,
        ),
        # Rows still holding their case data inline (migration 210), the
        # work list of the background move; empty once it is done.
        Index(
            content_blobs.INLINE_INDEXES[1][0],
            "id",
            postgresql_where=text(content_blobs.INLINE_INDEXES[1][2]),
        ),
    )

    id = Column(String, primary_key=True)
    generation_id = Column(
        String, ForeignKey("response_generations.id", ondelete="CASCADE"), nullable=False
    )  # Parent generation job
    # Cascades from the task (migration 140), like the parent job does.
    task_id = Column(
        String, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=True
    )  # Associated task ID
    model_id = Column(String, nullable=False)  # Model used for generation
    # prompt_id removed - prompts table dropped in issue #759
    # Prompt functionality now in generation_structure field
    # Input case data: the task fields the prompt was built from, stored once
    # in content_blobs (migration 209) and referenced here; ``case_data`` reads
    # and sets it (content_blobs.content_attribute). A query loads the text
    # only when it asks for it (content_blobs.undefer_texts). The inline
    # column only holds values of rows the backfill (migration 210) has not
    # reached yet and goes with the cleanup migration.
    case_data_sha256 = Column(
        String(64),
        ForeignKey(
            "content_blobs.sha256", name="fk_generations_case_data_sha256"
        ),
        nullable=True,
        index=True,
    )
    _case_data_inline = Column("case_data", Text, nullable=True)
    _case_data_text = content_blobs.text_property(_case_data_inline, case_data_sha256)
    case_data = content_blobs.content_attribute(content_blobs.GENERATION_FIELDS[0])
    response_content = Column(Text, nullable=False)  # Generated response
    # Reasoning text the provider returned beside the answer (thinking
    # blocks, thought summaries, reasoning_content; see
    # ai_services/reasoning.py), plus any reasoning that leaked into the
    # answer ahead of a stray </think>, moved there by the generation worker
    # (base_service.split_leaked_reasoning).
    # NULL when it returned none. Research data only: never parsed, scored
    # or shown to judges (migration 131).
    reasoning = Column(Text, nullable=True)
    usage_stats = Column(JSON, nullable=True)  # Token usage and costs
    # Additional response metadata
    response_metadata = Column(JSON, nullable=True)
    status = Column(String, default="completed", nullable=False)  # completed, failed
    error_message = Column(Text, nullable=True)  # Error message if failed
    # Phase 6.6: academic-rigor metadata promoted to discrete columns
    # for SQL-level slicing (added in migration 040). The same keys
    # remain in response_metadata / usage_stats JSON for the long tail.
    seed = Column(Integer, nullable=True)
    finish_reason = Column(String(64), nullable=True)
    truncated = Column(Boolean, nullable=False, server_default=text("false"))
    refusal = Column(Boolean, nullable=False, server_default=text("false"))
    error_type = Column(String(64), nullable=True)
    latency_ms = Column(Integer, nullable=True)
    input_tokens = Column(Integer, nullable=True)
    output_tokens = Column(Integer, nullable=True)
    # Multi-run support (migration 041): zero-indexed trial number within
    # the parent ResponseGeneration. Unique on (generation_id, run_index).
    run_index = Column(Integer, nullable=False, server_default=text("0"))
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    # Migration 143: the requests the provider client sent for this
    # generation, as sent (ai_services.request_capture), and the SHA-256 of
    # the first one in canonical JSON. A format retry keeps the first answer
    # in first_response_content and sets retried.
    request_record = Column(JSONB, nullable=True)
    request_sha256 = Column(String(64), nullable=True, index=True)
    first_response_content = Column(Text, nullable=True)
    retried = Column(Boolean, nullable=False, server_default=text("false"))

    # Parsing support for LLM response structure
    parsed_annotation = Column(JSONB, nullable=True)  # Structured Label Studio format
    parse_status = Column(
        String, default="pending"
    )  # "pending", "success", "failed", "validation_error"
    parse_error = Column(Text, nullable=True)  # Error message for debugging
    parse_metadata = Column(JSON, nullable=True)  # {retry_count: int, last_attempt: datetime, ...}

    # Label config versioning (tracks which schema version was used for parsing)
    label_config_version = Column(String(50), nullable=True)  # e.g., "v1", "v2"
    label_config_snapshot = Column(Text, nullable=True)  # Exact schema at parse time

    # Relationships
    generation = relationship("ResponseGeneration")
    # task relationship removed - old task system cleanup
    # prompt relationship removed - prompts table dropped in issue #759

    def __repr__(self):
        return f"<Generation(id={self.id}, generation_id={self.generation_id}, model_id={self.model_id})>"


class EvaluationRun(Base):
    """Project-level evaluation run record"""

    __tablename__ = "evaluation_runs"
    __table_args__ = (
        # Partial unique index that backs the human-graded singleton run
        # upsert in services.evaluation.human_eval_runs. Declared here (in
        # addition to migration 037) so `Base.metadata.create_all()` —
        # used by the test conftest and any ad-hoc fresh DB setup — picks
        # it up; otherwise the ON CONFLICT clause has no constraint to
        # match and the helper raises InvalidColumnReference.
        Index(
            "uq_human_eval_run_per_project_metric",
            "project_id",
            "model_id",
            unique=True,
            postgresql_where=text(
                "model_id = 'human' "
                "AND (eval_metadata ->> 'evaluation_type') = 'korrektur_falloesung'"
            ),
        ),
        # The running runs, which the reaper of orphaned runs
        # (orphaned_evaluation_runs.reap, every 5 minutes) reads; without it
        # every sweep scanned the table (migration 205).
        Index(
            "ix_evaluation_runs_running",
            "id",
            postgresql_where=text("status = 'running'"),
        ),
    )

    id = Column(String, primary_key=True)
    task_id = Column(String, nullable=True)  # Associated task ID (legacy)
    project_id = Column(
        String, ForeignKey("projects.id", ondelete="CASCADE"), nullable=True, index=True
    )
    model_id = Column(String, nullable=False)  # Model that was evaluated
    evaluation_type_ids = Column(JSON, nullable=False)  # List of evaluation type IDs used
    metrics = Column(JSON, nullable=False)  # Evaluation metrics as JSON
    # Additional evaluation metadata
    eval_metadata = Column(JSON, nullable=True)
    status = Column(
        String, default="completed", nullable=False
    )  # pending, running, paused, completed, failed, cancelled
    error_message = Column(Text, nullable=True)  # Error message if failed
    # Number of samples evaluated
    samples_evaluated = Column(Integer, nullable=True)
    # Flag indicating if per-sample results are available
    has_sample_results = Column(Boolean, default=False, nullable=False)
    created_by = Column(String, nullable=False)  # User who ran the evaluation
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    # Lifecycle (issue #198, migration 078): pause marker + retry counter.
    paused_at = Column(DateTime(timezone=True), nullable=True)
    retry_count = Column(Integer, default=0, server_default="0", nullable=False)

    # Relationships
    # task relationship removed - old task system cleanup
    task_evaluations = relationship(
        "TaskEvaluation", back_populates="evaluation_run", cascade="all, delete-orphan"
    )
    judge_runs = relationship(
        "EvaluationJudgeRun", back_populates="evaluation_run", cascade="all, delete-orphan"
    )

    def __repr__(self):
        return f"<EvaluationRun(id={self.id}, project_id={self.project_id}, model_id={self.model_id})>"


class EvaluationJudgeRun(Base):
    """Per-judge-run child of EvaluationRun (migration 042).

    One row per (judge_model, run_index). Lets one EvaluationRun fan out into
    a multi-judge ensemble or repeated-same-judge runs without flattening the
    user-visible "evaluation job" concept. TaskEvaluation rows hang off these.
    """

    __tablename__ = "evaluation_judge_runs"
    __table_args__ = (
        Index(
            "uq_evaluation_judge_runs_eval_model_index",
            "evaluation_id",
            "judge_model_id",
            "run_index",
            unique=True,
        ),
    )

    id = Column(String, primary_key=True)
    evaluation_id = Column(
        String,
        ForeignKey("evaluation_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Nullable for non-judge metrics (deterministic evaluators have no model).
    judge_model_id = Column(String, nullable=True)
    run_index = Column(Integer, nullable=False, server_default=text("0"))
    status = Column(String, nullable=False, server_default=text("'pending'"))
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    samples_evaluated = Column(Integer, nullable=True)
    error_message = Column(Text, nullable=True)
    metric_parameters_snapshot = Column(JSONB, nullable=True)

    evaluation_run = relationship("EvaluationRun", back_populates="judge_runs")
    task_evaluations = relationship(
        "TaskEvaluation", back_populates="judge_run", cascade="all, delete-orphan"
    )

    def __repr__(self):
        return (
            f"<EvaluationJudgeRun(id={self.id}, evaluation_id={self.evaluation_id}, "
            f"judge_model_id={self.judge_model_id}, run_index={self.run_index})>"
        )


class EvaluationRunMetric(Base):
    """Individual evaluation metric results"""

    __tablename__ = "evaluation_run_metrics"

    id = Column(String, primary_key=True)
    evaluation_id = Column(String, ForeignKey("evaluation_runs.id"), nullable=False)
    evaluation_type_id = Column(String, ForeignKey("evaluation_types.id"), nullable=False)
    value = Column(Float, nullable=False)  # The metric value
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    # Relationships
    evaluation_run = relationship("EvaluationRun")
    evaluation_type = relationship("EvaluationType")

    def __repr__(self):
        return f"<EvaluationRunMetric(evaluation_id={self.evaluation_id}, type={self.evaluation_type_id}, value={self.value})>"


class TaskEvaluation(Base):
    """Per-task evaluation results for drill-down analysis

    Stores per-task metrics enabling detailed performance analysis,
    confusion matrix computation, and identification of failure patterns.
    """

    __tablename__ = "task_evaluations"
    __table_args__ = (
        # Rows still holding a text inline (migration 210), the work list of
        # the background move; empty once it is done.
        Index(
            content_blobs.INLINE_INDEXES[0][0],
            "id",
            postgresql_where=text(content_blobs.INLINE_INDEXES[0][2]),
        ),
        # The same for the judge prompts (migration 213).
        Index(
            content_blobs.INLINE_INDEXES[2][0],
            "id",
            postgresql_where=text(content_blobs.INLINE_INDEXES[2][2]),
        ),
    )

    id = Column(String, primary_key=True)
    evaluation_id = Column(
        String, ForeignKey("evaluation_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Migration 042 added the column (nullable + backfilled). Migration 043
    # tightened to NOT NULL after every writer (run_evaluation, immediate
    # eval, falloesung_tasks, korrektur grader, import_export) was updated
    # to populate it.
    judge_run_id = Column(
        String,
        ForeignKey("evaluation_judge_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    task_id = Column(String, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    generation_id = Column(String, ForeignKey("generations.id", ondelete="SET NULL"), nullable=True)
    annotation_id = Column(String, ForeignKey("annotations.id", ondelete="SET NULL"), nullable=True, index=True)

    # Field-level results
    field_name = Column(String, nullable=False, index=True)
    # Issue #111: discrete carrier of the evaluation config id. Previously
    # encoded inside ``field_name`` as ``"{config_id}|{pred_field}|{ref_field}"``;
    # readers had to ``split('|', 1)`` on every query. New writes populate this
    # column directly so downstream aggregators can filter cleanly. Nullable
    # because legacy rows (pre-migration 057) only carry the pipe-encoded form
    # — the migration backfills pipe-encoded rows; bare-name legacy rows stay
    # NULL (documented in ``workers/tasks.py::_normalize_field_key``).
    evaluation_config_id = Column(String, nullable=True, index=True)
    answer_type = Column(String, nullable=False)

    # Ground truth and prediction: JSON values, each stored once in
    # content_blobs (migration 209) as its JSON text and referenced here;
    # ``ground_truth`` and ``prediction`` read and set them
    # (content_blobs.content_attribute). A query loads the texts only when it
    # asks for them (content_blobs.undefer_texts). The inline columns only
    # hold values of rows the backfill (migration 210) has not reached yet
    # and go with the cleanup migration.
    ground_truth_sha256 = Column(
        String(64),
        ForeignKey(
            "content_blobs.sha256", name="fk_task_evaluations_ground_truth_sha256"
        ),
        nullable=True,
        index=True,
    )
    prediction_sha256 = Column(
        String(64),
        ForeignKey(
            "content_blobs.sha256", name="fk_task_evaluations_prediction_sha256"
        ),
        nullable=True,
        index=True,
    )
    # none_as_null: clearing an inline value must write SQL NULL, not JSON
    # null, which the move trigger would store as the row's text.
    _ground_truth_inline = Column("ground_truth", JSON(none_as_null=True), nullable=True)
    _prediction_inline = Column("prediction", JSON(none_as_null=True), nullable=True)
    _ground_truth_text = content_blobs.text_property(_ground_truth_inline, ground_truth_sha256)
    _prediction_text = content_blobs.text_property(_prediction_inline, prediction_sha256)
    ground_truth = content_blobs.content_attribute(content_blobs.TASK_EVALUATION_FIELDS[0])
    prediction = content_blobs.content_attribute(content_blobs.TASK_EVALUATION_FIELDS[1])

    # Computed metrics for this sample. Native JSONB (migration 087): the
    # score readers filter with has_key and slim the blob via jsonb_each on
    # every row — as text JSON each of those paid a full reparse per row
    # (issue #280).
    metrics = Column(JSONB, nullable=False)
    # Pass/fail status
    passed = Column(Boolean, nullable=True, index=True)  # None: no pass rule (MoverScore)
    confidence_score = Column(Float, nullable=True)

    # Metadata
    error_message = Column(Text, nullable=True)
    processing_time_ms = Column(Integer, nullable=True)
    # Prompt provenance for LLM judge evaluations: a JSON value or None,
    # stored once in content_blobs (migration 213) and referenced here;
    # ``judge_prompts_used`` reads and sets it. The inline column, renamed
    # ``judge_prompts_used_inline`` so that raw SQL naming
    # ``te.judge_prompts_used`` reads the function of that name, only holds
    # values of rows the background move has not reached yet. Unlike the
    # other texts it is not deferred: it loads with the entity, as the
    # inline column did, because platform and overlay readers (the Korrektur
    # grader lookups) read it from entities their plain queries load.
    judge_prompts_used_sha256 = Column(
        String(64),
        ForeignKey(
            "content_blobs.sha256", name="fk_task_evaluations_judge_prompts_used_sha256"
        ),
        nullable=True,
        index=True,
    )
    _judge_prompts_used_inline = Column(
        "judge_prompts_used_inline", JSON(none_as_null=True), nullable=True
    )
    _judge_prompts_used_text = content_blobs.text_property(
        _judge_prompts_used_inline, judge_prompts_used_sha256, deferred=False
    )
    judge_prompts_used = content_blobs.content_attribute(content_blobs.JUDGE_PROMPTS_FIELD)
    # Phase 6.6: academic-rigor metadata for the per-call judge invocation,
    # promoted to discrete columns for SQL slicing (migration 040). These
    # columns and raw_output are the only copy (migration 203): the call
    # keys no column holds (temperature, retries, provider, billing ids,
    # error_type) stay under metrics[criterion].details.call_metadata, or
    # metrics["<criterion>_response"]._call_metadata for a single-score judge.
    seed = Column(Integer, nullable=True)
    finish_reason = Column(String(64), nullable=True)
    truncated = Column(Boolean, nullable=False, server_default=text("false"))
    refusal = Column(Boolean, nullable=False, server_default=text("false"))
    error_type = Column(String(64), nullable=True)
    latency_ms = Column(Integer, nullable=True)
    input_tokens = Column(Integer, nullable=True)
    output_tokens = Column(Integer, nullable=True)
    raw_output = Column(Text, nullable=True)
    # Reasoning text the judge model returned beside raw_output (migration
    # 131). NULL when it returned none; never read by score parsing.
    raw_reasoning = Column(Text, nullable=True)
    # First-class grader identity for human-graded evaluation rows (e.g.
    # korrektur_falloesung). Nullable because LLM-judge rows have no
    # human grader. Added in migration 037.
    created_by = Column(
        String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # How the grading of a submitted answer came about (migration 171, core
    # 2.101): ``submit`` (the grading on submit), ``regrade`` (an explicit
    # re-grade run), ``batch`` (a plain batch run, "Evaluation starten" or
    # a research run) or ``gap_fill`` (a batch row its run's finalize found
    # to fill a gap, the student's grade). NULL for a model generation's row, a human grading
    # and every row written before 2.101 (but a re-grade run's row and a
    # teacher-released batch row, which migration 187 gave their origin).
    # A ``batch`` row never replaces an
    # on-submit or re-grade row as the current grading of its cell
    # (``current_scores``, ``task_evaluation_gap_fill_only``).
    grading_origin = Column(String(16), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    # Stamped on every ORM update (migration 106), so in-place grade changes
    # (human revisions, grade-scale recomputes) are detectable. NULL = the
    # row was never updated after insert.
    updated_at = Column(DateTime(timezone=True), nullable=True, onupdate=func.now())

    # Relationships
    evaluation_run = relationship("EvaluationRun", back_populates="task_evaluations")
    judge_run = relationship("EvaluationJudgeRun", back_populates="task_evaluations")
    # Note: task and generation relationships available via foreign keys

    def __repr__(self):
        return f"<TaskEvaluation(id={self.id}, evaluation_id={self.evaluation_id}, task_id={self.task_id}, passed={self.passed})>"


class TaskEvaluationMetricKeys(Base):
    """The cell columns, metric keys and lite metrics of every
    ``task_evaluations`` row.

    A narrow mirror kept by triggers on ``task_evaluations`` (migrations 138
    and 139): one row per task evaluation with its run, task, subject
    (annotation or generation), evaluation config, field name and creation
    time, the top-level keys of its metrics as a sorted JSONB array (``[]``
    when metrics is not an object), and ``metrics_lite``: the metrics without
    the heavy nested fields score extraction never reads
    (``task_evaluation_metrics_lite``, the same function the read-time
    projection in ``routers/evaluations/metrics_lite.py`` calls).

    Readers that need only cells, keys or scores read this table instead of
    the metrics blob, whose de-TOAST ran past the API's 15 s statement
    timeout: the evaluation counters of the project tiles, the project list,
    the dashboard and the hourly ``project_summaries`` refresh (1.36M rows /
    12 GB on dev), and the project-level by-task-model grid of the
    evaluations page (ZJS Fälle: 160k rows whose judge rubric text the old
    query de-TOASTed for every request). No application code writes it.
    """

    __tablename__ = "task_evaluation_metric_keys"

    task_evaluation_id = Column(String, primary_key=True)
    evaluation_id = Column(String, nullable=False, index=True)
    # Indexed (migration 139) for the grid's joins to the latest generation
    # and annotation of each cell: without them the planner could only
    # filter one side against the materialized other, which on a
    # misestimate ran a 307M-comparison nested loop (12.5 s on ZJS Fälle).
    annotation_id = Column(String, nullable=True, index=True)
    generation_id = Column(String, nullable=True, index=True)
    evaluation_config_id = Column(String, nullable=True)
    metric_keys = Column(JSONB, nullable=False)
    # Migration 139.
    task_id = Column(String, nullable=False)
    field_name = Column(String, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False)
    metrics_lite = Column(JSONB, nullable=False)
    # Migration 170: what ``current_scores`` needs from the ``details`` the
    # lite metrics drop. ``review_status``: ``task_evaluation_review_status``
    # (NULL for a row never held, ``released``, else the waiting status);
    # ``has_result``: ``task_evaluation_has_result`` (a score or a
    # successful feedback-only judge result).
    review_status = Column(String, nullable=True)
    has_result = Column(Boolean, nullable=False, server_default=sa.false())
    # Migration 171: the row's ``grading_origin`` and
    # ``task_evaluation_gap_fill_only(grading_origin, metrics)`` (a plain
    # batch row a teacher has not released: it ranks below on-submit and
    # re-grade rows, ``current_scores``).
    grading_origin = Column(String(16), nullable=True)
    gap_fill_only = Column(Boolean, nullable=False, server_default=sa.false())
    # Migration 194: ``task_evaluation_detail_grade_points(metrics)``, the
    # ``details.grade_points`` the lite metrics drop, as ``{metric: points}``
    # (NULL when no metric carries any), so the hourly leaderboard recompute
    # lifts the grade points of older rows without reading the metrics blob.
    detail_grade_points = Column(JSONB, nullable=True)


# The function that derives the keys and the triggers that keep
# ``task_evaluation_metric_keys`` in step with ``task_evaluations`` for every
# writer (ORM, raw-SQL migrations and scripts, the overlay): insert and the
# cell columns' updates (including the ON DELETE SET NULL of annotation and
# generation) upsert the row, delete and truncate remove it. Migrations 138
# and 139 run the same statements (kept verbatim there; a migration never
# imports the models); a schema built with ``Base.metadata.create_all`` (the
# test databases) gets them through the ``after_create`` listener below.
# Every statement is idempotent, as that listener fires on each create_all.
#
# The columns migration 139 added, for a long-lived test database whose
# mirror table create_all built before them (create_all skips an existing
# table); ``backfill_task_evaluation_metric_keys`` fills them and sets them
# NOT NULL.
TASK_EVALUATION_METRIC_KEYS_COLUMNS = """
ALTER TABLE task_evaluation_metric_keys
    ADD COLUMN IF NOT EXISTS task_id VARCHAR,
    ADD COLUMN IF NOT EXISTS field_name VARCHAR,
    ADD COLUMN IF NOT EXISTS created_at TIMESTAMP WITH TIME ZONE,
    ADD COLUMN IF NOT EXISTS metrics_lite JSONB,
    ADD COLUMN IF NOT EXISTS review_status VARCHAR,
    ADD COLUMN IF NOT EXISTS has_result BOOLEAN NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS grading_origin VARCHAR(16),
    ADD COLUMN IF NOT EXISTS gap_fill_only BOOLEAN NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS detail_grade_points JSONB
"""
# Migration 171's column of ``task_evaluations``, for a long-lived test
# database whose table create_all built before it.
TASK_EVALUATIONS_GRADING_ORIGIN_COLUMN = (
    "ALTER TABLE task_evaluations ADD COLUMN IF NOT EXISTS grading_origin VARCHAR(16)"
)
# The release state of a row, the SQL twin of
# ``metric_filters.row_review_status``: per metric, the details of a blob
# (``m[k].details``) and a flat ``<metric>_details`` sibling; a review with a
# non-null status gives that status (a non-string one: ``draft``), else a
# ``feedback_only`` result gives ``draft``. The row's state is the smallest
# status other than ``released``, else ``released``, else NULL.
TASK_EVALUATION_REVIEW_STATUS_FUNCTION = """
CREATE OR REPLACE FUNCTION task_evaluation_review_status(m jsonb) RETURNS varchar AS $fn$
    WITH d AS (
        SELECT v -> 'details' AS details
        FROM jsonb_each(CASE WHEN jsonb_typeof(m) = 'object' THEN m ELSE '{}'::jsonb END) AS j(k, v)
        WHERE jsonb_typeof(v) = 'object' AND jsonb_typeof(v -> 'details') = 'object'
        UNION ALL
        SELECT v
        FROM jsonb_each(CASE WHEN jsonb_typeof(m) = 'object' THEN m ELSE '{}'::jsonb END) AS j(k, v)
        WHERE jsonb_typeof(v) = 'object' AND right(k, 8) = '_details'
    ), s AS (
        SELECT CASE
            WHEN jsonb_typeof(details -> 'review') = 'object'
                 AND COALESCE(jsonb_typeof(details -> 'review' -> 'status'), 'null') <> 'null'
            THEN CASE WHEN jsonb_typeof(details -> 'review' -> 'status') = 'string'
                      THEN details -> 'review' ->> 'status' ELSE 'draft' END
            WHEN details -> 'feedback_only' = 'true'::jsonb THEN 'draft'
        END AS status
        FROM d
    )
    SELECT COALESCE(
        (SELECT min(status COLLATE "C") FROM s WHERE status <> 'released'),
        (SELECT 'released' FROM s WHERE status = 'released' LIMIT 1)
    )
$fn$ LANGUAGE sql IMMUTABLE PARALLEL SAFE
"""
# Whether a row may only fill a gap (migration 171), the SQL twin of
# ``current_scores.gap_fill_only``: its ``grading_origin`` is ``batch`` and
# no metric's details (a blob's ``details``, or a flat ``<metric>_details``
# sibling) record a teacher's release (``review.status = "released"`` and
# ``review.released_by = "teacher"``).
TASK_EVALUATION_GAP_FILL_ONLY_FUNCTION = """
CREATE OR REPLACE FUNCTION task_evaluation_gap_fill_only(origin varchar, m jsonb)
RETURNS boolean AS $fn$
    SELECT COALESCE(origin = 'batch', false) AND NOT EXISTS (
        SELECT 1
        FROM jsonb_each(CASE WHEN jsonb_typeof(m) = 'object' THEN m ELSE '{}'::jsonb END) AS j(k, v),
        LATERAL (
            SELECT v -> 'details' AS d
            UNION ALL
            SELECT v WHERE right(k, 8) = '_details'
        ) x
        WHERE jsonb_typeof(v) = 'object'
          AND jsonb_typeof(x.d) = 'object'
          AND jsonb_typeof(x.d -> 'review') = 'object'
          AND x.d -> 'review' ->> 'status' = 'released'
          AND x.d -> 'review' ->> 'released_by' = 'teacher'
    )
$fn$ LANGUAGE sql IMMUTABLE PARALLEL SAFE
"""
# Whether a row carries a result, the SQL twin of
# ``current_scores.row_has_score`` over the full metrics: a non-error metric
# that is a number, a ``{"value": <number>}`` blob, a successful
# ``feedback_only`` judge result, or (not for ``*_response`` keys) a blob
# ``metric_values.coerce_metric_value`` reads a number from (the primary key
# of a dict ``value``, else ``total_score`` or ``score``). ``error`` is
# truthy as in Python: anything but null, false, 0, "", [] and {}.
TASK_EVALUATION_HAS_RESULT_FUNCTION = """
CREATE OR REPLACE FUNCTION task_evaluation_has_result(m jsonb) RETURNS boolean AS $fn$
    SELECT COALESCE(bool_or(
        k <> 'error' AND (
            jsonb_typeof(v) = 'number'
            OR (jsonb_typeof(v) = 'object' AND (
                jsonb_typeof(v -> 'value') = 'number'
                OR (jsonb_typeof(v -> 'details') = 'object'
                    AND v -> 'details' -> 'feedback_only' = 'true'::jsonb
                    AND (v -> 'error' IS NULL OR v -> 'error' IN (
                        'null'::jsonb, 'false'::jsonb, '0'::jsonb, '""'::jsonb,
                        '[]'::jsonb, '{}'::jsonb)))
                OR (right(k, 9) <> '_response' AND (
                    jsonb_typeof(v -> 'total_score') = 'number'
                    OR jsonb_typeof(v -> 'score') = 'number'
                    OR (jsonb_typeof(v -> 'value') = 'object' AND jsonb_typeof(
                        v -> 'value' -> NULLIF(CASE
                            WHEN v -> 'primary_metric_key' IS NULL OR v -> 'primary_metric_key' IN (
                                'null'::jsonb, 'false'::jsonb, '0'::jsonb, '""'::jsonb,
                                '[]'::jsonb, '{}'::jsonb)
                            THEN (SELECT key FROM jsonb_object_keys(v -> 'value') AS key LIMIT 1)
                            WHEN jsonb_typeof(v -> 'primary_metric_key') = 'string'
                            THEN v ->> 'primary_metric_key'
                        END, '')) = 'number')
                ))
            ))
        )), false)
    FROM jsonb_each(CASE WHEN jsonb_typeof(m) = 'object' THEN m ELSE '{}'::jsonb END) AS j(k, v)
$fn$ LANGUAGE sql IMMUTABLE PARALLEL SAFE
"""
# The metrics without the heavy nested fields (``details``, ``method``,
# ``raw``, ``justification``) of each metric value; ``{}`` when metrics is
# not an object. Score extraction (``_extract_primary_score`` /
# ``coerce_metric_value``) reads only what survives.
TASK_EVALUATION_METRICS_LITE_FUNCTION = """
CREATE OR REPLACE FUNCTION task_evaluation_metrics_lite(m jsonb) RETURNS jsonb AS $fn$
    SELECT COALESCE(jsonb_object_agg(k,
        CASE WHEN jsonb_typeof(v) = 'object'
             THEN v - 'details' - 'method' - 'raw' - 'justification'
             ELSE v END
      ), '{}'::jsonb)
    FROM jsonb_each(CASE WHEN jsonb_typeof(m) = 'object' THEN m ELSE '{}'::jsonb END) AS j(k, v)
$fn$ LANGUAGE sql IMMUTABLE PARALLEL SAFE
"""
# The ``details.grade_points`` of each metric that carries a number there, as
# ``{metric: points}``; NULL when none does or metrics is not an object
# (migration 194). The leaderboard lifts them into ``<metric>_grade_points``
# for rows without that flat key (``aggregate_summaries._recompute_src_sql``).
TASK_EVALUATION_DETAIL_GRADE_POINTS_FUNCTION = """
CREATE OR REPLACE FUNCTION task_evaluation_detail_grade_points(m jsonb) RETURNS jsonb AS $fn$
    SELECT jsonb_object_agg(k, v -> 'details' -> 'grade_points')
    FROM jsonb_each(CASE WHEN jsonb_typeof(m) = 'object' THEN m ELSE '{}'::jsonb END) AS j(k, v)
    WHERE jsonb_typeof(v -> 'details' -> 'grade_points') = 'number'
$fn$ LANGUAGE sql IMMUTABLE PARALLEL SAFE
"""
TASK_EVALUATION_METRIC_KEYS_FUNCTION = """
CREATE OR REPLACE FUNCTION task_evaluation_metric_keys(m jsonb) RETURNS jsonb AS $fn$
    SELECT CASE WHEN jsonb_typeof(m) = 'object'
        THEN COALESCE((SELECT jsonb_agg(k ORDER BY k) FROM jsonb_object_keys(m) AS k), '[]'::jsonb)
        ELSE '[]'::jsonb
    END
$fn$ LANGUAGE sql IMMUTABLE PARALLEL SAFE
"""
TASK_EVALUATION_METRIC_KEYS_SYNC_FUNCTION = """
CREATE OR REPLACE FUNCTION task_evaluation_metric_keys_sync() RETURNS trigger AS $fn$
BEGIN
    IF TG_OP = 'TRUNCATE' THEN
        TRUNCATE task_evaluation_metric_keys;
        RETURN NULL;
    END IF;
    IF TG_OP = 'DELETE' OR (TG_OP = 'UPDATE' AND NEW.id IS DISTINCT FROM OLD.id) THEN
        DELETE FROM task_evaluation_metric_keys WHERE task_evaluation_id = OLD.id;
    END IF;
    IF TG_OP IN ('INSERT', 'UPDATE') THEN
        INSERT INTO task_evaluation_metric_keys (
            task_evaluation_id, evaluation_id, annotation_id, generation_id,
            evaluation_config_id, metric_keys, task_id, field_name, created_at,
            metrics_lite, review_status, has_result, grading_origin, gap_fill_only,
            detail_grade_points
        ) VALUES (
            NEW.id, NEW.evaluation_id, NEW.annotation_id, NEW.generation_id,
            NEW.evaluation_config_id, task_evaluation_metric_keys(NEW.metrics),
            NEW.task_id, NEW.field_name, NEW.created_at,
            task_evaluation_metrics_lite(NEW.metrics),
            task_evaluation_review_status(NEW.metrics),
            task_evaluation_has_result(NEW.metrics),
            NEW.grading_origin,
            task_evaluation_gap_fill_only(NEW.grading_origin, NEW.metrics),
            task_evaluation_detail_grade_points(NEW.metrics)
        )
        ON CONFLICT (task_evaluation_id) DO UPDATE SET
            evaluation_id = EXCLUDED.evaluation_id,
            annotation_id = EXCLUDED.annotation_id,
            generation_id = EXCLUDED.generation_id,
            evaluation_config_id = EXCLUDED.evaluation_config_id,
            metric_keys = EXCLUDED.metric_keys,
            task_id = EXCLUDED.task_id,
            field_name = EXCLUDED.field_name,
            created_at = EXCLUDED.created_at,
            metrics_lite = EXCLUDED.metrics_lite,
            review_status = EXCLUDED.review_status,
            has_result = EXCLUDED.has_result,
            grading_origin = EXCLUDED.grading_origin,
            gap_fill_only = EXCLUDED.gap_fill_only,
            detail_grade_points = EXCLUDED.detail_grade_points;
    END IF;
    RETURN NULL;
END;
$fn$ LANGUAGE plpgsql
"""
TASK_EVALUATION_METRIC_KEYS_ROW_TRIGGER = """
CREATE OR REPLACE TRIGGER trg_task_evaluation_metric_keys
AFTER INSERT OR DELETE OR UPDATE OF
    id, evaluation_id, annotation_id, generation_id, evaluation_config_id, metrics,
    task_id, field_name, created_at, grading_origin
ON task_evaluations
FOR EACH ROW EXECUTE FUNCTION task_evaluation_metric_keys_sync()
"""
TASK_EVALUATION_METRIC_KEYS_TRUNCATE_TRIGGER = """
CREATE OR REPLACE TRIGGER trg_task_evaluation_metric_keys_truncate
AFTER TRUNCATE ON task_evaluations
FOR EACH STATEMENT EXECUTE FUNCTION task_evaluation_metric_keys_sync()
"""
# The indexes of migration 139, for the same long-lived test database.
TASK_EVALUATION_METRIC_KEYS_INDEXES = (
    "CREATE INDEX IF NOT EXISTS ix_task_evaluation_metric_keys_generation_id "
    "ON task_evaluation_metric_keys (generation_id)",
    "CREATE INDEX IF NOT EXISTS ix_task_evaluation_metric_keys_annotation_id "
    "ON task_evaluation_metric_keys (annotation_id)",
)
TASK_EVALUATION_METRIC_KEYS_DDL = (
    TASK_EVALUATIONS_GRADING_ORIGIN_COLUMN,
    TASK_EVALUATION_METRIC_KEYS_COLUMNS,
    *TASK_EVALUATION_METRIC_KEYS_INDEXES,
    TASK_EVALUATION_METRICS_LITE_FUNCTION,
    TASK_EVALUATION_METRIC_KEYS_FUNCTION,
    TASK_EVALUATION_REVIEW_STATUS_FUNCTION,
    TASK_EVALUATION_HAS_RESULT_FUNCTION,
    TASK_EVALUATION_GAP_FILL_ONLY_FUNCTION,
    TASK_EVALUATION_DETAIL_GRADE_POINTS_FUNCTION,
    TASK_EVALUATION_METRIC_KEYS_SYNC_FUNCTION,
    TASK_EVALUATION_METRIC_KEYS_ROW_TRIGGER,
    TASK_EVALUATION_METRIC_KEYS_TRUNCATE_TRIGGER,
)
# On the metadata, not a table: both tables must exist first, and the
# listener also brings a long-lived test database (whose tables create_all
# skipped) to the current trigger definitions.
for _statement in TASK_EVALUATION_METRIC_KEYS_DDL:
    sa_event.listen(
        Base.metadata,
        "after_create",
        sa.DDL(_statement).execute_if(dialect="postgresql"),
    )
del _statement


# Migration 209's trigger and read functions (content_blobs.DDL), on the
# metadata: they need task_evaluations, generations and content_blobs.
for _statement in content_blobs.DDL:
    sa_event.listen(
        Base.metadata,
        "after_create",
        sa.DDL(_statement).execute_if(dialect="postgresql"),
    )
del _statement


class GradingReviewEvent(Base):
    """One entry of the review history of a grading (a ``task_evaluations``
    row, AI or human): who drafted, edited, checked, released or took back
    which grading when, and what its review looked like before and after.

    Append-only, like ``task_rubric_review_events`` for the grading sheets.
    The review workflow of an overlay writes it (core 2.92); the vocabulary
    of ``event`` and the JSON shapes of ``review_before``, ``review_after``,
    ``diff`` and ``context`` are the overlay's. ``review_before`` and
    ``review_after`` are snapshots of the row's review state (for the
    feedback judge, ``details.review``) around the event; ``metric`` names
    the metric whose review it is and ``evaluation_config_id`` its config,
    so the entry stays readable after its row is gone.

    Migration 166 backfilled it from the review JSON the rows held then,
    only with what that JSON records exactly (``context.backfill`` is true):
    ``released`` at ``released_at`` (``context.released_by`` ``judge`` or
    ``teacher``; the teacher is known when the release call also stamped
    ``checked_by`` or ``reviewed_by``), ``checked`` at ``checked_at`` by
    ``checked_by`` when that was a call of its own, and ``updated`` at
    ``updated_at`` by ``reviewed_by`` when the last change was neither (an
    edit, a check cleared, a release taken back: the JSON does not say
    which). The latest backfilled entry of a review carries it as
    ``review_after``.

    People are only ever in columns, never in the JSON (core 2.97,
    migration 169): ``actor_id`` is who made the step, and the people a
    review snapshot names (``reviewed_by``, ``checked_by``) are
    ``reviewed_by_before``, ``checked_by_before``, ``reviewed_by_after`` and
    ``checked_by_after``. A writer may still hand in snapshots that carry
    them, or a ``diff`` whose ``changes`` list has an entry for
    ``reviewed_by`` or ``checked_by`` (``{"field": ..., "before": ...,
    "after": ...}``): :func:`_grading_review_event_people_to_columns` moves
    them to their columns on insert (a column the writer set wins) and
    strips them from the JSON. A CHECK refuses ``reviewed_by`` and
    ``checked_by`` keys in ``review_before``, ``review_after``, ``context``
    and ``diff``, and such entries in ``diff.changes``, so no other path
    stores them either. Every person column is ``ON DELETE SET NULL``, so
    deleting an account empties it and leaves no id of that person in the
    entry.

    A ``BEFORE UPDATE`` trigger (migrations 166 and 169, and
    :data:`GRADING_REVIEW_EVENTS_DDL` on a schema built from the
    models) refuses every UPDATE except one: setting link columns
    (:data:`GRADING_REVIEW_EVENT_NULLABLE_LINKS`: the grading, the
    submission and the person columns) to NULL, which their ``ON DELETE SET
    NULL`` actions need. DELETE stays allowed (project and task cascades).
    """

    __tablename__ = "grading_review_events"

    id = Column(String, primary_key=True)  # uuid4 str, set by the writer
    project_id = Column(
        String, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    task_id = Column(String, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    # The grading the event is about, and the submission it grades.
    task_evaluation_id = Column(
        String, ForeignKey("task_evaluations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    annotation_id = Column(
        String, ForeignKey("annotations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    evaluation_config_id = Column(String, nullable=True)
    metric = Column(String(64), nullable=True)
    actor_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # The people the review snapshots name (their ``reviewed_by`` and
    # ``checked_by``), kept here instead of in the JSON (migration 169).
    reviewed_by_before = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    checked_by_before = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    reviewed_by_after = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    checked_by_after = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    event = Column(String(24), nullable=False)
    created_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    review_before = Column(JSONB, nullable=True)
    review_after = Column(JSONB, nullable=True)
    diff = Column(JSONB, nullable=True)
    app_version = Column(String(128), nullable=True)  # app_version.app_version()
    context = Column(JSONB, nullable=True)

    __table_args__ = (
        Index("ix_grading_review_events_project_created", "project_id", "created_at"),
        Index("ix_grading_review_events_evaluation_created", "task_evaluation_id", "created_at"),
        # The export's keyset pages, migration 216.
        Index("ix_grading_review_events_project_created_id", "project_id", "created_at", "id"),
    )


#: The keys of a review snapshot that name a person (a user id).
GRADING_REVIEW_PERSON_KEYS = ("reviewed_by", "checked_by")
#: Where each of them goes: ``(JSON column, key) -> person column``.
GRADING_REVIEW_PERSON_COLUMNS = {
    ("review_before", "reviewed_by"): "reviewed_by_before",
    ("review_before", "checked_by"): "checked_by_before",
    ("review_after", "reviewed_by"): "reviewed_by_after",
    ("review_after", "checked_by"): "checked_by_after",
}
#: The person columns besides ``actor_id``.
GRADING_REVIEW_PERSON_FIELDS = tuple(GRADING_REVIEW_PERSON_COLUMNS.values())
#: The columns the append-only trigger lets an UPDATE set to NULL (their
#: ``ON DELETE SET NULL`` actions), and nothing else.
GRADING_REVIEW_EVENT_NULLABLE_LINKS = (
    "task_evaluation_id",
    "annotation_id",
    "actor_id",
    *GRADING_REVIEW_PERSON_FIELDS,
)


def split_review_people(snapshot):
    """``(snapshot without its person keys, {key: user id})`` for a review
    snapshot (``review_before`` / ``review_after``). A snapshot that is no
    dict comes back as is; a person key whose value is empty is dropped
    without an id. Pure: the input is not changed."""
    if not isinstance(snapshot, dict) or not any(k in snapshot for k in GRADING_REVIEW_PERSON_KEYS):
        return snapshot, {}
    people = {}
    rest = {}
    for key, value in snapshot.items():
        if key in GRADING_REVIEW_PERSON_KEYS:
            if value is not None and value != "":
                people[key] = str(value)
        else:
            rest[key] = value
    return rest, people


def split_diff_people(diff):
    """``(diff without its people, {person column: user id})`` for the
    ``diff`` of an entry. An entry of ``diff["changes"]`` whose ``field`` is
    ``reviewed_by`` or ``checked_by`` names a person: its ``before`` goes to
    the ``_before`` column, its ``after`` to the ``_after`` column (the first
    entry with an id wins), and the entry is dropped; so are top-level
    ``reviewed_by`` / ``checked_by`` keys. A ``changes`` list left empty is
    dropped, and a diff left empty becomes ``None``. A diff that is no dict
    or names nobody comes back as is. Pure: the input is not changed."""
    if not isinstance(diff, dict):
        return diff, {}
    changes = diff.get("changes")
    if not isinstance(changes, list):
        changes = None
    person_changes, kept = [], []
    for change in changes or ():
        names_person = isinstance(change, dict) and change.get("field") in GRADING_REVIEW_PERSON_KEYS
        (person_changes if names_person else kept).append(change)
    if not person_changes and not any(k in diff for k in GRADING_REVIEW_PERSON_KEYS):
        return diff, {}
    people = {}
    for change in person_changes:
        for side, json_column in (("before", "review_before"), ("after", "review_after")):
            value = change.get(side)
            column = GRADING_REVIEW_PERSON_COLUMNS[(json_column, change["field"])]
            if value is not None and value != "" and column not in people:
                people[column] = str(value)
    rest = {k: v for k, v in diff.items() if k not in GRADING_REVIEW_PERSON_KEYS}
    if changes is not None:
        if kept:
            rest["changes"] = kept
        else:
            del rest["changes"]
    return rest or None, people


@sa_event.listens_for(GradingReviewEvent, "before_insert")
def _grading_review_event_people_to_columns(mapper, connection, target):
    """Move the people a review snapshot or the ``diff`` names into their
    columns (see :class:`GradingReviewEvent`), so a writer that still hands
    in JSON with ``reviewed_by`` / ``checked_by`` stores them only there. A
    column the writer set itself wins; the snapshots come before the
    ``diff``. An id that is no longer a user fills no column (as ``ON
    DELETE SET NULL`` would have left it) and is stripped all the same. The
    JSON is replaced by a copy, never changed in place (a writer may share
    one dict between entries)."""
    named = []
    for json_column in ("review_before", "review_after"):
        original = getattr(target, json_column)
        snapshot, people = split_review_people(original)
        if snapshot is not original:
            setattr(target, json_column, snapshot)
        named.extend(
            (GRADING_REVIEW_PERSON_COLUMNS[(json_column, key)], user_id)
            for key, user_id in people.items()
        )
    diff, people = split_diff_people(target.diff)
    if diff is not target.diff:
        target.diff = diff
    named.extend(people.items())
    named = [(column, user_id) for column, user_id in named if getattr(target, column) is None]
    if not named:
        return
    users = set(
        connection.execute(
            sa.select(User.id).where(User.id.in_({user_id for _, user_id in named}))
        ).scalars()
    )
    for column, user_id in named:
        if user_id in users and getattr(target, column) is None:
            setattr(target, column, user_id)


# The append-only rule of ``grading_review_events`` and its CHECK against
# people in the JSON. Migrations 166 and 169 run the same statements (kept
# verbatim there; a migration never imports the models); a schema built
# with ``Base.metadata.create_all`` (the test databases) gets them through
# the ``after_create`` listener below.
GRADING_REVIEW_EVENTS_APPEND_ONLY_FUNCTION = """
CREATE OR REPLACE FUNCTION grading_review_events_append_only() RETURNS trigger AS $fn$
DECLARE
    -- The one exception: an UPDATE may set these link columns to NULL (the
    -- grading, the submission and the people; their ON DELETE SET NULL
    -- actions, e.g. when an account is deleted) and change nothing else.
    links CONSTANT text[] := ARRAY[@LINKS@];
    old_row CONSTANT jsonb := to_jsonb(OLD);
    new_row CONSTANT jsonb := to_jsonb(NEW);
    link text;
BEGIN
    IF (new_row - links) IS DISTINCT FROM (old_row - links) THEN
        RAISE EXCEPTION 'grading_review_events is append-only'
            USING ERRCODE = 'restrict_violation';
    END IF;
    FOREACH link IN ARRAY links LOOP
        IF new_row -> link IS DISTINCT FROM old_row -> link
           AND jsonb_typeof(new_row -> link) IS DISTINCT FROM 'null' THEN
            RAISE EXCEPTION 'grading_review_events is append-only'
                USING ERRCODE = 'restrict_violation';
        END IF;
    END LOOP;
    RETURN NEW;
END;
$fn$ LANGUAGE plpgsql
""".replace("@LINKS@", ", ".join(f"'{c}'" for c in GRADING_REVIEW_EVENT_NULLABLE_LINKS))
GRADING_REVIEW_EVENTS_APPEND_ONLY_TRIGGER = """
CREATE TRIGGER trg_grading_review_events_append_only
BEFORE UPDATE ON grading_review_events
FOR EACH ROW EXECUTE FUNCTION grading_review_events_append_only()
"""
# No person in the JSON (migration 169). PostgreSQL only (``?|``), like the
# trigger, so it is added as DDL rather than as a table CheckConstraint.
GRADING_REVIEW_EVENTS_NO_PEOPLE_IN_JSON = """
ALTER TABLE grading_review_events ADD CONSTRAINT ck_grading_review_events_no_people_in_json
CHECK (
    NOT (jsonb_typeof(review_before) = 'object' AND review_before ?| ARRAY['reviewed_by', 'checked_by'])
    AND NOT (jsonb_typeof(review_after) = 'object' AND review_after ?| ARRAY['reviewed_by', 'checked_by'])
    AND NOT (jsonb_typeof(context) = 'object' AND context ?| ARRAY['reviewed_by', 'checked_by'])
    AND NOT (jsonb_typeof(diff) = 'object' AND diff ?| ARRAY['reviewed_by', 'checked_by'])
    AND NOT (
        jsonb_typeof(diff -> 'changes') = 'array'
        AND jsonb_path_exists(
            diff -> 'changes', 'strict $[*] ? (@.field == "reviewed_by" || @.field == "checked_by")'
        )
    )
)
"""
GRADING_REVIEW_EVENTS_DDL = (
    GRADING_REVIEW_EVENTS_APPEND_ONLY_FUNCTION,
    GRADING_REVIEW_EVENTS_APPEND_ONLY_TRIGGER,
    GRADING_REVIEW_EVENTS_NO_PEOPLE_IN_JSON,
)
for _statement in GRADING_REVIEW_EVENTS_DDL:
    sa_event.listen(
        GradingReviewEvent.__table__,
        "after_create",
        sa.DDL(_statement).execute_if(dialect="postgresql"),
    )
del _statement


def backfill_task_evaluation_metric_keys(connection) -> None:
    """Add the mirror rows a database is missing and fill the columns of
    migration 139 where they are empty, then make those NOT NULL, e.g. for a
    long-lived test database whose task evaluations predate the triggers,
    and bring the columns of migrations 170, 171 and 194 up to date.
    Deployed databases are filled by migrations 138, 139, 170 and 194 (171
    needs no fill: no row has an origin before it)."""
    connection.execute(
        text(
            "INSERT INTO task_evaluation_metric_keys (task_evaluation_id, evaluation_id, "
            "annotation_id, generation_id, evaluation_config_id, metric_keys, task_id, "
            "field_name, created_at, metrics_lite) "
            "SELECT te.id, te.evaluation_id, te.annotation_id, te.generation_id, "
            "te.evaluation_config_id, task_evaluation_metric_keys(te.metrics), te.task_id, "
            "te.field_name, te.created_at, task_evaluation_metrics_lite(te.metrics) "
            "FROM task_evaluations te LEFT JOIN task_evaluation_metric_keys k "
            "ON k.task_evaluation_id = te.id "
            "WHERE k.task_evaluation_id IS NULL OR k.created_at IS NULL "
            "ON CONFLICT (task_evaluation_id) DO UPDATE SET task_id = EXCLUDED.task_id, "
            "field_name = EXCLUDED.field_name, created_at = EXCLUDED.created_at, "
            "metrics_lite = EXCLUDED.metrics_lite"
        )
    )
    connection.execute(
        text(
            "ALTER TABLE task_evaluation_metric_keys "
            "ALTER COLUMN task_id SET NOT NULL, ALTER COLUMN field_name SET NOT NULL, "
            "ALTER COLUMN created_at SET NOT NULL, ALTER COLUMN metrics_lite SET NOT NULL"
        )
    )
    # Migration 170's columns.
    connection.execute(
        text(
            "UPDATE task_evaluation_metric_keys k SET "
            "review_status = task_evaluation_review_status(te.metrics), "
            "has_result = task_evaluation_has_result(te.metrics) "
            "FROM task_evaluations te WHERE te.id = k.task_evaluation_id AND ("
            "k.review_status IS DISTINCT FROM task_evaluation_review_status(te.metrics) "
            "OR k.has_result IS DISTINCT FROM task_evaluation_has_result(te.metrics))"
        )
    )
    # Migration 171's columns.
    connection.execute(
        text(
            "UPDATE task_evaluation_metric_keys k SET "
            "grading_origin = te.grading_origin, "
            "gap_fill_only = task_evaluation_gap_fill_only(te.grading_origin, te.metrics) "
            "FROM task_evaluations te WHERE te.id = k.task_evaluation_id AND ("
            "k.grading_origin IS DISTINCT FROM te.grading_origin "
            "OR k.gap_fill_only IS DISTINCT FROM "
            "task_evaluation_gap_fill_only(te.grading_origin, te.metrics))"
        )
    )
    # Migration 194's column.
    connection.execute(
        text(
            "UPDATE task_evaluation_metric_keys k SET "
            "detail_grade_points = task_evaluation_detail_grade_points(te.metrics) "
            "FROM task_evaluations te WHERE te.id = k.task_evaluation_id AND "
            "k.detail_grade_points IS DISTINCT FROM "
            "task_evaluation_detail_grade_points(te.metrics)"
        )
    )


# Backward-compatibility aliases (old names -> new names)
Evaluation = EvaluationRun
EvaluationMetric = EvaluationRunMetric
EvaluationSampleResult = TaskEvaluation


class LLMModel(Base):
    """LLM model definitions stored in database"""

    __tablename__ = "llm_models"

    id = Column(String, primary_key=True)  # e.g., "gpt-4", "claude-3-sonnet"
    name = Column(String, nullable=False)  # Human-readable name
    description = Column(Text, nullable=True)  # Description of the model
    provider = Column(String, nullable=False)  # e.g., "openai", "anthropic", "huggingface"
    model_type = Column(String, nullable=False)  # e.g., "chat", "completion", "embedding"
    capabilities = Column(
        JSON, nullable=False
    )  # List of capabilities like ["text_generation", "reasoning"]
    # JSON schema for model configuration
    config_schema = Column(JSON, nullable=True)
    # Default configuration parameters
    default_config = Column(JSON, nullable=True)
    # Pricing per million tokens (USD)
    input_cost_per_million = Column(Float, nullable=True)
    output_cost_per_million = Column(Float, nullable=True)
    # Prices beside the base ones (migration 207): cached-input and
    # cache-write prices per million tokens and the long-context tier, as in
    # the YAML's ``pricing`` (provider_capabilities.ModelCost). NULL bills
    # every input token at input_cost_per_million.
    pricing = Column(JSON, nullable=True)
    # Model-specific parameter constraints (temperature, max_tokens, etc.)
    parameter_constraints = Column(JSON, nullable=True)
    # Provider-recommended parameter values (migration 046). Shape:
    #   {default: {key: value, ...},
    #    evaluation: {key: value, ...},   # optional override for eval mode
    #    provenance: {source: URL, retrieved: ISO-date}}
    # NULL = no recommendation; UI shows "keine Empfehlung" badge.
    # Worker resolution priority: user_per_model > user_project >
    # recommended[mode] > recommended.default > SYSTEM_DEFAULTS
    # then constraints.parameter_constraints clamps the final value.
    recommended_parameters = Column(JSON, nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    # --- BYOM columns (migration 080) -------------------------------------
    # Official = shipped via the YAML catalog seed. Custom rows are
    # user-registered OpenAI-compatible endpoints; they are never official
    # and are exempt from the seeder's deactivation sweep and the drift
    # checker (both filter on is_official).
    is_official = Column(Boolean, default=False, server_default=sa.false(), nullable=False)
    # Creator of a custom model. SET NULL so deleting a user keeps shared/
    # public models usable (then only superadmins can edit them).
    created_by = Column(
        String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Project-style visibility for custom models: private (creator only),
    # org-shared via model_organizations, or public (usable by everyone,
    # editable only by creator/superadmin — models have no public_role).
    # Official rows keep both flags false (check constraint below).
    is_private = Column(Boolean, default=False, server_default=sa.false(), nullable=False)
    is_public = Column(Boolean, default=False, server_default=sa.false(), nullable=False)
    # OpenAI-compatible endpoint of a custom model. The PK of a custom row
    # is a generated "custom-<uuid>" and is NEVER sent to the remote server;
    # endpoint_model_name carries the remote "model" string instead.
    base_url = Column(String(500), nullable=True)
    endpoint_model_name = Column(String(255), nullable=True)
    # False = open endpoint (e.g. local vLLM/Ollama) — runs without a
    # per-user credential from custom_model_credentials.
    requires_api_key = Column(Boolean, default=True, server_default=sa.true(), nullable=False)
    # Requests to a custom endpoint that generation runs keep in flight at
    # once (migration 133); NULL = the worker default
    # (generation/endpoint_slots.py). Further jobs wait in the Celery queue,
    # not at the provider, where the wait would count toward their time limit.
    max_concurrent_requests = Column(Integer, nullable=True)
    # Seconds a custom endpoint may stay silent in one call (migration 135,
    # 30-1500): before the first byte of its streamed answer and between two
    # chunks; NULL = the default of 300 (ai_services/call_deadline.py). A
    # grading on submit whose judge has a longer timeout than the quick lane
    # allows runs on the slow lane (immediate_eval_dispatch.grading_lane).
    request_timeout_seconds = Column(Integer, nullable=True)
    # Position of an official row in the catalog (migration 163): the seed
    # writes each model's index in llm_models.yaml, whose list order is the
    # order users pick models in (see llm_model_display_order). NULL for
    # custom models, which list after the catalog.
    display_order = Column(Integer, nullable=True)
    # Official row added at runtime by a superadmin through
    # /api/admin/llm-models/models (migration 179) instead of llm_models.yaml.
    # The seed neither overwrites nor deactivates such a row; once the YAML
    # lists the same id, the seed takes the row over and clears the flag.
    # Always false for YAML rows and for custom (BYOM) rows.
    added_via_api = Column(Boolean, default=False, server_default=sa.false(), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Organizations a custom model is shared with (usage grant, not edit)
    model_organizations = relationship(
        "ModelOrganization", back_populates="model", cascade="all, delete-orphan"
    )
    organizations = relationship(
        "Organization", secondary="model_organizations", viewonly=True
    )

    __table_args__ = (
        sa.CheckConstraint(
            "NOT (is_private AND is_public)",
            name="ck_llm_models_visibility_exclusive",
        ),
        sa.CheckConstraint(
            "is_official OR (base_url IS NOT NULL AND endpoint_model_name IS NOT NULL)",
            name="ck_llm_models_custom_endpoint_required",
        ),
        sa.CheckConstraint(
            "NOT is_official OR (NOT is_private AND NOT is_public)",
            name="ck_llm_models_official_no_visibility_flags",
        ),
        sa.CheckConstraint(
            "max_concurrent_requests IS NULL OR max_concurrent_requests >= 1",
            name="ck_llm_models_max_concurrent_requests_positive",
        ),
        sa.CheckConstraint(
            "request_timeout_seconds IS NULL OR "
            "request_timeout_seconds BETWEEN 30 AND 1500",
            name="ck_llm_models_request_timeout_seconds_range",
        ),
        sa.CheckConstraint(
            "NOT added_via_api OR is_official",
            name="ck_llm_models_added_via_api_official",
        ),
        sa.Index(
            "ix_llm_models_is_public",
            "is_public",
            postgresql_where=sa.text("is_public = true"),
        ),
    )

    def __repr__(self):
        return f"<LLMModel(id={self.id}, name={self.name}, provider={self.provider})>"


def llm_model_display_order() -> tuple:
    """ORDER BY of every model list a user picks from.

    Catalog rows come in llm_models.yaml order (grouped by provider, newest
    and most capable first within a provider); rows without a position
    (custom models) follow, by provider and name. Without an ORDER BY the
    database returns rows in storage order, which puts models added or
    updated later at the end of the list.
    """
    return (
        LLMModel.display_order.asc().nulls_last(),
        LLMModel.provider,
        LLMModel.name,
        LLMModel.id,
    )


class ModelOrganization(Base):
    """Many-to-many link between custom LLM models and organizations.

    Mirrors ProjectOrganization (services/shared/project_models.py). A row
    grants members of the organization *usage* of the model — never edit
    rights: editing base_url could redirect other users' stored credentials
    to an attacker-controlled endpoint, so edits stay with creator/superadmin.
    """

    __tablename__ = "model_organizations"

    id = Column(String, primary_key=True)
    model_id = Column(
        String,
        ForeignKey("llm_models.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    organization_id = Column(
        String,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # SET NULL (unlike ProjectOrganization's plain FK): deleting the user who
    # shared a model must not break or revoke the org's access.
    assigned_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    model = relationship("LLMModel", back_populates="model_organizations")
    organization = relationship("Organization")

    __table_args__ = (
        sa.UniqueConstraint("model_id", "organization_id", name="unique_model_organization"),
    )

    def __repr__(self):
        return f"<ModelOrganization(model_id={self.model_id}, org_id={self.organization_id})>"


class CustomModelCredential(Base):
    """Per-user, per-model encrypted API key for custom (BYOM) models.

    Sharing a custom model shares only its endpoint definition — every user
    stores their OWN key here before using it (unless the model has
    requires_api_key=False). Fernet ciphertext via encryption_service, same
    format as the per-provider User.encrypted_*_api_key columns.
    Deliberately personal: exempt from the org require_private_keys
    shared-billing machinery.
    """

    __tablename__ = "custom_model_credentials"

    id = Column(String, primary_key=True)
    user_id = Column(
        String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    model_id = Column(
        String, ForeignKey("llm_models.id", ondelete="CASCADE"), nullable=False, index=True
    )
    encrypted_api_key = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        sa.UniqueConstraint("user_id", "model_id", name="unique_custom_model_credential"),
    )

    def __repr__(self):
        return f"<CustomModelCredential(user_id={self.user_id}, model_id={self.model_id})>"


class CustomModelOrgCredential(Base):
    """Org-owned (shared) encrypted API key for a custom (BYOM) model.

    The org-level counterpart of :class:`CustomModelCredential`: one shared
    key per ``(organization, model)`` so an org can provision a single key
    for a custom model instead of every member entering their own. Mirrors
    :class:`OrganizationApiKey` (per-provider org key), including its unique
    scope — here ``(organization_id, model_id)``.

    Consulted only when the org runs shared-billing mode
    (``settings.require_private_keys`` is False) and the invoking user has no
    personal :class:`CustomModelCredential`; see
    ``user_aware_ai_service.get_ai_service_for_model_row``. The model owner's
    key is NEVER used implicitly. Fernet ciphertext via encryption_service,
    same format as the other encrypted-key columns.
    """

    __tablename__ = "custom_model_org_credentials"

    id = Column(String, primary_key=True)
    organization_id = Column(
        String,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    model_id = Column(
        String, ForeignKey("llm_models.id", ondelete="CASCADE"), nullable=False, index=True
    )
    encrypted_api_key = Column(Text, nullable=False)
    # SET NULL: deleting the admin who set the shared key must not revoke the
    # org's access to it (same rationale as ModelOrganization.assigned_by).
    created_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    __table_args__ = (
        sa.UniqueConstraint(
            "organization_id", "model_id", name="unique_custom_model_org_credential"
        ),
    )

    def __repr__(self):
        return (
            f"<CustomModelOrgCredential(org_id={self.organization_id}, "
            f"model_id={self.model_id})>"
        )


# ProjectEvaluationConfig model removed - old task system cleanup

# Note: Prompt class removed in Issue #759 (using generation_structure in projects.generation_structure instead)
# Note: GenerationConfig class removed in migration 411540fa6c40 (using JSONB in projects.generation_config instead)


class UserColumnPreferences(Base):
    """User column preferences for LLM interactions table per task"""

    __tablename__ = "user_column_preferences"

    id = Column(String, primary_key=True)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    task_id = Column(String, nullable=True)
    # JSON object with column visibility settings
    column_settings = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Relationships
    user = relationship("User")
    # task relationship removed - old task system cleanup

    # Unique constraint to ensure one preference per user per task
    __table_args__ = (
        sa.UniqueConstraint("user_id", "task_id", name="unique_user_task_preferences"),
    )

    def __repr__(self):
        return (
            f"<UserColumnPreferences(id={self.id}, user_id={self.user_id}, task_id={self.task_id})>"
        )


class NotificationType(str, Enum):
    """Types of notifications in the system"""

    # Project lifecycle notifications (updated from task-based)
    PROJECT_CREATED = "project_created"
    PROJECT_UPDATED = "project_updated"
    PROJECT_SHARED = "project_shared"
    PROJECT_COMPLETED = "project_completed"
    PROJECT_DELETED = "project_deleted"
    PROJECT_ARCHIVED = "project_archived"
    PROJECT_PUBLISHED = "project_published"

    # Data management notifications
    DATA_IMPORT_SUCCESS = "data_import_success"
    DATA_IMPORT_FAILED = "data_import_failed"
    DATA_EXPORT_COMPLETED = "data_export_completed"
    DATA_UPLOAD_COMPLETED = "data_upload_completed"

    # Annotation and labeling notifications
    ANNOTATION_COMPLETED = "annotation_completed"
    ANNOTATION_ASSIGNED = "annotation_assigned"
    LABELING_CONFIG_UPDATED = "labeling_config_updated"
    ANNOTATION_BATCH_COMPLETED = "annotation_batch_completed"

    # Task assignment notifications
    TASK_ASSIGNED = "task_assigned"
    TASK_ASSIGNMENT_REMOVED = "task_assignment_removed"
    TASK_DUE_SOON = "task_due_soon"
    TASK_OVERDUE = "task_overdue"

    # Korrektur (proprietary) — assignment of a per-item correction job
    KORREKTUR_ASSIGNED = "korrektur_assigned"

    # LLM generation notifications
    LLM_GENERATION_COMPLETED = "llm_generation_completed"
    LLM_GENERATION_FAILED = "llm_generation_failed"
    EVALUATION_COMPLETED = "evaluation_completed"
    EVALUATION_FAILED = "evaluation_failed"

    # A new grading arrived for an annotation the recipient submitted. One
    # type per grading source, so each is its own row in the settings.
    EVALUATION_RECEIVED_HUMAN = "evaluation_received_human"
    EVALUATION_RECEIVED_IMMEDIATE = "evaluation_received_immediate"
    EVALUATION_RECEIVED_BATCH = "evaluation_received_batch"
    # A grading held back for review (a feedback-only judge result, core
    # 2.41) was released to the recipient by a teacher.
    EVALUATION_RELEASED = "evaluation_released"
    # A fellow participant graded the recipient's submission in a project
    # with peer review on (feedback only, never a grade).
    PEER_FEEDBACK_RECEIVED = "peer_feedback_received"

    # A project editor returned the recipient's submission (withdrew it for
    # them, with a reason); the recipient can hand in again.
    SUBMISSION_RETURNED = "submission_returned"

    # Organization notifications
    ORGANIZATION_INVITATION_SENT = "organization_invitation_sent"
    ORGANIZATION_INVITATION_ACCEPTED = "organization_invitation_accepted"
    MEMBER_JOINED = "member_joined"

    # System notifications
    SYSTEM_ALERT = "system_alert"
    ERROR_OCCURRED = "error_occurred"
    MODEL_API_KEY_INVALID = "model_api_key_invalid"
    SYSTEM_MAINTENANCE = "system_maintenance"
    SECURITY_ALERT = "security_alert"
    API_QUOTA_WARNING = "api_quota_warning"
    PERFORMANCE_ALERT = "performance_alert"

    # Profile notifications
    PROFILE_CONFIRMATION_DUE = "profile_confirmation_due"

    # Long running operations
    LONG_RUNNING_OPERATION_UPDATE = "long_running_operation_update"


class Notification(Base):
    """User notification model"""

    __tablename__ = "notifications"

    id = Column(String, primary_key=True)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    organization_id = Column(String, ForeignKey("organizations.id"), nullable=True)
    type = Column(
        SQLEnum(NotificationType, values_callable=lambda obj: [e.value for e in obj]),
        nullable=False,
    )
    title = Column(String, nullable=False)
    message = Column(Text, nullable=False)
    data = Column(JSON, nullable=True)  # Additional context data (task_id, etc.)
    is_read = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Relationships
    user = relationship("User")
    organization = relationship("Organization")

    __table_args__ = (
        # A user's unread notifications: the unread count and list, the
        # per-type de-duplication of a fan-out and the stats (migration 205).
        # ix_notifications_user_created_id (migration 056) serves the
        # stream cursor over all of them.
        Index(
            "ix_notifications_unread_user",
            "user_id",
            "type",
            "created_at",
            postgresql_where=text("is_read = false"),
        ),
    )

    def __repr__(self):
        return f"<Notification(id={self.id}, type={self.type}, user_id={self.user_id}, is_read={self.is_read})>"


class UserNotificationPreference(Base):
    """User preferences for different notification types"""

    __tablename__ = "notification_preferences"

    id = Column(String, primary_key=True)
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    notification_type = Column(String, nullable=False)
    email_enabled = Column(Boolean, nullable=False, default=False)
    in_app_enabled = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Relationships
    user = relationship("User")

    # Unique constraint to ensure one preference per user per notification type
    __table_args__ = (
        sa.UniqueConstraint(
            "user_id", "notification_type", name="unique_user_notification_preference"
        ),
    )

    def __repr__(self):
        return (
            f"<UserNotificationPreference(user_id={self.user_id}, "
            f"type={self.notification_type}, "
            f"in_app={self.in_app_enabled}, email={self.email_enabled})>"
        )


class SyncStatus(str, Enum):
    """Annotation sync status options"""

    SYNCED = "synced"
    PENDING = "pending"
    FAILED = "failed"
    CONFLICT = "conflict"


class HumanEvaluationConfig(Base):
    """Configuration for human evaluation of LLM responses"""

    __tablename__ = "human_evaluation_configs"

    id = Column(String, primary_key=True)
    task_id = Column(String, nullable=True, unique=True)
    evaluation_project_id = Column(
        String, nullable=True
    )  # External project ID for evaluation (deprecated)
    evaluator_count = Column(Integer, default=3, nullable=False)  # Target number of evaluators
    randomization_seed = Column(Integer, nullable=True)  # For reproducible response ordering
    blinding_enabled = Column(
        Boolean, default=True, nullable=False
    )  # Whether to anonymize model names
    include_human_responses = Column(
        Boolean, default=False, nullable=False
    )  # Mix in human responses
    status = Column(String, default="pending", nullable=False)  # pending, active, completed
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    # Relationships
    # task relationship removed - old task system cleanup

    def __repr__(self):
        return (
            f"<HumanEvaluationConfig(id={self.id}, task_id={self.task_id}, status={self.status})>"
        )


class HumanEvaluationResult(Base):
    """Individual human evaluation result for an LLM response"""

    __tablename__ = "human_evaluation_results"

    id = Column(String, primary_key=True)
    config_id = Column(String, ForeignKey("human_evaluation_configs.id"), nullable=False)
    task_id = Column(String, nullable=True)
    response_id = Column(String, nullable=False)  # Anonymized response identifier
    evaluator_id = Column(String, nullable=False)  # Anonymous evaluator identifier

    # Likert scale ratings (1-5)
    correctness_score = Column(Integer, nullable=False)  # How accurate and factually correct
    completeness_score = Column(Integer, nullable=False)  # How thoroughly addresses question
    style_score = Column(Integer, nullable=False)  # How clear, well-written, professional
    usability_score = Column(Integer, nullable=False)  # How useful and actionable

    # Optional feedback
    comments = Column(Text, nullable=True)

    # Evaluation metadata
    evaluation_time_seconds = Column(Float, nullable=True)  # Time spent evaluating
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    # Relationships
    config = relationship("HumanEvaluationConfig")
    # task relationship removed - old task system cleanup

    # Unique constraint to prevent duplicate evaluations
    __table_args__ = (
        sa.UniqueConstraint(
            "config_id",
            "response_id",
            "evaluator_id",
            name="unique_evaluation_per_response_evaluator",
        ),
    )

    def __repr__(self):
        return f"<HumanEvaluationResult(id={self.id}, response_id={self.response_id}, evaluator_id={self.evaluator_id})>"


class HumanEvaluationSession(Base):
    """Human evaluation session tracking (Issue #483)"""

    __tablename__ = "human_evaluation_sessions"

    id = Column(String, primary_key=True)
    project_id = Column(
        String, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    evaluator_id = Column(
        String, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    session_type = Column(String(50), nullable=False)  # 'likert' or 'preference'
    items_evaluated = Column(Integer, default=0, nullable=False)
    total_items = Column(Integer, nullable=True)
    status = Column(
        String(50), default="active", nullable=False, index=True
    )  # active, paused, completed
    session_config = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    completed_at = Column(DateTime(timezone=True), nullable=True)

    # Relationships
    evaluator = relationship("User", foreign_keys=[evaluator_id])

    def __repr__(self):
        return f"<HumanEvaluationSession(id={self.id}, type={self.session_type}, status={self.status})>"


class PreferenceRanking(Base):
    """Blind preference ranking for human evaluation (Issue #483)"""

    __tablename__ = "preference_rankings"

    id = Column(String, primary_key=True)
    session_id = Column(
        String,
        ForeignKey("human_evaluation_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    task_id = Column(String, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    response_a_id = Column(String, nullable=False)  # Anonymized reference
    response_b_id = Column(String, nullable=False)  # Anonymized reference
    winner = Column(String(10), nullable=False)  # 'a', 'b', or 'tie'
    confidence = Column(Float, nullable=True)  # 0.0 to 1.0
    reasoning = Column(Text, nullable=True)
    time_spent_seconds = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    # Relationships
    session = relationship("HumanEvaluationSession", foreign_keys=[session_id])

    def __repr__(self):
        return f"<PreferenceRanking(id={self.id}, winner={self.winner})>"


class LikertScaleEvaluation(Base):
    """Likert scale evaluation for human assessment (Issue #483)"""

    __tablename__ = "likert_scale_evaluations"

    id = Column(String, primary_key=True)
    session_id = Column(
        String,
        ForeignKey("human_evaluation_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    task_id = Column(String, ForeignKey("tasks.id", ondelete="CASCADE"), nullable=False, index=True)
    response_id = Column(String, nullable=False)
    dimension = Column(String(100), nullable=False, index=True)  # e.g., 'accuracy', 'clarity'
    rating = Column(Integer, nullable=False)  # 1-5 scale
    comment = Column(Text, nullable=True)
    time_spent_seconds = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    # Relationships
    session = relationship("HumanEvaluationSession", foreign_keys=[session_id])

    __table_args__ = (
        CheckConstraint('rating >= 1 AND rating <= 5', name='check_likert_rating_range'),
    )

    def __repr__(self):
        return f"<LikertScaleEvaluation(id={self.id}, dimension={self.dimension}, rating={self.rating})>"


# Note: IgnoredEnterpriseProject class removed in migration 411540fa6c40 (legacy enterprise feature)

# ===================================================================
# Native Annotation System Models
# ===================================================================


# Legacy annotation models removed - migrated to project_models.py
# Removed: AnnotationTemplate, AnnotationProject, AnnotationAssignment,
# NativeAnnotation, AnnotationVersion, AnnotationComment, AnnotationActivity


class FeatureFlag(Base):
    """A feature flag row.

    The registry, the evaluation rules and the admin API live in the
    platform's ``feature_flags`` package and ``routers/feature_flags.py``
    (core 2.42; extended owned them from 2.27 to 2.41). A row whose name no
    loaded package registers is kept and listed as unregistered. ``state`` is one of ``off``,
    ``everyone``, ``allowlist`` or ``everyone_except``; for ``allowlist`` the
    matching ``FeatureFlagTarget`` rows name the users and organizations it
    applies to, for ``everyone_except`` the ones it leaves out.
    """

    __tablename__ = "feature_flags"
    __table_args__ = (
        CheckConstraint(
            "state IN ('off', 'everyone', 'allowlist', 'everyone_except')",
            name="ck_feature_flags_state",
        ),
    )

    id = Column(String, primary_key=True)
    name = Column(String, nullable=False, unique=True, index=True)
    description = Column(Text, nullable=True)
    state = Column(String(16), nullable=False, default="off", server_default="off")

    created_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    #: When an admin last changed the state or the targets; NULL until then.
    #: Set by the admin API only, so the registry sync (insert, description
    #: refresh) never makes a flag look changed by someone.
    updated_at = Column(DateTime(timezone=True), nullable=True)

    creator = relationship("User", back_populates="created_feature_flags")
    targets = relationship(
        "FeatureFlagTarget",
        back_populates="flag",
        cascade="all, delete-orphan",
        passive_deletes=True,
    )

    def __repr__(self):
        return f"<FeatureFlag(id={self.id}, name={self.name}, state={self.state})>"


class FeatureFlagTarget(Base):
    """One target of a feature flag, a user or an organization: an allowlist
    entry in state ``allowlist``, an exclusion in state ``everyone_except``."""

    __tablename__ = "feature_flag_targets"
    __table_args__ = (
        CheckConstraint(
            "(user_id IS NULL) <> (organization_id IS NULL)",
            name="ck_feature_flag_targets_one_target",
        ),
        UniqueConstraint("flag_id", "user_id", name="uq_feature_flag_targets_user"),
        UniqueConstraint(
            "flag_id", "organization_id", name="uq_feature_flag_targets_org"
        ),
    )

    id = Column(String, primary_key=True)
    flag_id = Column(
        String,
        ForeignKey("feature_flags.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    user_id = Column(String, ForeignKey("users.id", ondelete="CASCADE"), nullable=True)
    organization_id = Column(
        String, ForeignKey("organizations.id", ondelete="CASCADE"), nullable=True
    )
    created_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    flag = relationship("FeatureFlag", back_populates="targets")


# UserFeatureFlag and OrganizationFeatureFlag classes removed
# Only superadmins control feature flags globally

# DefaultPrompts class removed - Issue #759 deprecated the prompts system
# The new system uses generation_structure (JSONB field in projects table)


# ===================================================================
# Inter-Annotator Agreement System Models
# ===================================================================


class AgreementMetricType(str, Enum):
    """Metric types for inter-annotator agreement calculations"""

    COHEN_KAPPA = "cohen_kappa"
    FLEISS_KAPPA = "fleiss_kappa"
    PERCENT_AGREEMENT = "percent_agreement"
    KRIPPENDORFF_ALPHA = "krippendorff_alpha"
    PEARSON_CORRELATION = "pearson_correlation"
    SPEARMAN_CORRELATION = "spearman_correlation"
    INTRACLASS_CORRELATION = "intraclass_correlation"

    @classmethod
    def get_valid_metrics(cls) -> list[str]:
        """Get list of valid metric values for validation"""
        return [metric.value for metric in cls]

    @classmethod
    def from_string(cls, metric_str: str) -> "AgreementMetricType":
        """Convert string to AgreementMetricType enum with better error message"""
        try:
            return cls(metric_str.lower())
        except ValueError:
            valid_metrics = cls.get_valid_metrics()
            raise ValueError(
                f"Invalid agreement metric '{metric_str}'. "
                f"Valid metrics are: {', '.join(valid_metrics)}"
            )

    def get_display_name(self) -> str:
        """Get human-readable display name for the metric"""
        display_names = {
            self.COHEN_KAPPA: "Cohen's Kappa",
            self.FLEISS_KAPPA: "Fleiss' Kappa",
            self.PERCENT_AGREEMENT: "Percent Agreement",
            self.KRIPPENDORFF_ALPHA: "Krippendorff's Alpha",
            self.PEARSON_CORRELATION: "Pearson Correlation",
            self.SPEARMAN_CORRELATION: "Spearman Correlation",
            self.INTRACLASS_CORRELATION: "Intraclass Correlation",
        }
        return display_names.get(self, self.value)

    def is_pairwise_metric(self) -> bool:
        """Check if metric is calculated between pairs of annotators"""
        pairwise_metrics = {
            self.COHEN_KAPPA,
            self.PEARSON_CORRELATION,
            self.SPEARMAN_CORRELATION,
        }
        return self in pairwise_metrics

    def is_multi_annotator_metric(self) -> bool:
        """Check if metric can handle multiple annotators at once"""
        multi_annotator_metrics = {
            self.FLEISS_KAPPA,
            self.KRIPPENDORFF_ALPHA,
            self.INTRACLASS_CORRELATION,
        }
        return self in multi_annotator_metrics


class LLMLeaderboardScore(Base):
    """Precomputed per-(model, scope, period, metric) leaderboard rows.

    Populated by the Celery task `recompute_aggregates`. Read by
    /api/leaderboards/llm-models{,/{id},/compare}. Replaces the
    materialise-everything-into-Python pattern that OOMed prod 2026-05-19.

    `metric='average'` carries the cross-metric mean score that the default
    ranking sorts on. Per-specific-metric rows let the picker show the per-
    metric column without re-aggregating.
    """

    __tablename__ = "llm_leaderboard_scores"
    __table_args__ = (
        UniqueConstraint(
            "model_id",
            "project_scope_key",
            "period",
            "metric",
            name="uq_lls_scope",
        ),
        Index(
            "ix_lls_lookup",
            "project_scope_key",
            "period",
            "metric",
            "score",
        ),
    )

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    model_id = Column(String, nullable=False)
    # 'all' | 'public' | 'tum'. An explicit project filter reads
    # `LLMLeaderboardProjectStat` instead; an evaluation_type filter falls
    # back to live aggregation.
    project_scope_key = Column(String, nullable=False)
    period = Column(String, nullable=False)  # 'overall'|'monthly'|'weekly'
    metric = Column(String, nullable=False)
    score = Column(Float, nullable=True)
    ci_lower = Column(Float, nullable=True)
    ci_upper = Column(Float, nullable=True)
    samples_evaluated = Column(Integer, nullable=False, server_default=text("0"))
    evaluation_count = Column(Integer, nullable=False, server_default=text("0"))
    generation_count = Column(Integer, nullable=False, server_default=text("0"))
    last_evaluated_at = Column(DateTime(timezone=True), nullable=True)
    computed_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self):
        return (
            f"<LLMLeaderboardScore(model={self.model_id}, scope={self.project_scope_key}, "
            f"period={self.period}, metric={self.metric}, score={self.score})>"
        )


class LLMLeaderboardProjectStat(Base):
    """Precomputed per-(model, project, period, metric) summary statistics.

    Unlike `LLMLeaderboardScore`, a row holds the mergeable statistics of one
    project instead of a finished score: the value count, sum, sum of squared
    deviations from the mean (`m2`), minimum and maximum. Rows of any set of
    projects combine exactly into that set's count, mean and sample standard
    deviation, so the leaderboard serves an explicit project filter (one
    project or several, average or sum) without scanning task_evaluations.
    The per-(model, project) counters live in `LLMLeaderboardProjectRollup`.

    Rebuilt as a whole by the Celery task `recompute_aggregates`.
    """

    __tablename__ = "llm_leaderboard_project_stats"
    __table_args__ = (
        UniqueConstraint(
            "period",
            "project_id",
            "model_id",
            "metric",
            name="uq_llps_cell",
            postgresql_nulls_not_distinct=True,
        ),
    )

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    model_id = Column(String, nullable=False)
    # NULL for runs without a project (legacy rows); only the unfiltered
    # merge includes them, as the unfiltered live aggregation does.
    project_id = Column(String, nullable=True)
    period = Column(String, nullable=False)  # 'overall'|'monthly'|'weekly'
    metric = Column(String, nullable=False)
    n = Column(Integer, nullable=False)
    total = Column(Float, nullable=False)
    m2 = Column(Float, nullable=False)
    min_value = Column(Float, nullable=False)
    max_value = Column(Float, nullable=False)
    computed_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class LLMLeaderboardProjectRollup(Base):
    """Precomputed per-(model, project, period) leaderboard counters.

    Distinct evaluation runs, distinct generations, TaskEvaluation rows and
    the latest run completion of one model in one project. A run and its
    generations belong to one project, so the counters of several projects
    add up (the latest completion takes the maximum). Rebuilt with
    `LLMLeaderboardProjectStat`.
    """

    __tablename__ = "llm_leaderboard_project_rollups"
    __table_args__ = (
        UniqueConstraint(
            "period",
            "project_id",
            "model_id",
            name="uq_llpr_cell",
            postgresql_nulls_not_distinct=True,
        ),
    )

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    model_id = Column(String, nullable=False)
    project_id = Column(String, nullable=True)  # NULL: runs without a project
    period = Column(String, nullable=False)
    evaluation_count = Column(Integer, nullable=False)
    generation_count = Column(Integer, nullable=False)
    samples_evaluated = Column(Integer, nullable=False)
    last_evaluated_at = Column(DateTime(timezone=True), nullable=True)
    computed_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ProjectSummary(Base):
    """Precomputed per-(project, period) counters that feed the dashboard
    and per-project tiles. Populated by `recompute_aggregates`.

    `evaluation_pairs_count` is the de-noised count of (subject, evaluation
    config, metric) cells scored in completed evaluation runs, as defined by
    aggregate_summaries.count_eval_pairs_by_project (which the live fallback
    for projects without a row uses too).

    `available_models` is the JSONB list of distinct generation model_ids
    for this project, so the model picker doesn't have to DISTINCT-scan
    generations on every request.
    """

    __tablename__ = "project_summaries"
    __table_args__ = (
        # uq_ps_scope's index serves the (project_id, period) lookups
        # (migration 204 dropped the duplicate ix_ps_lookup).
        UniqueConstraint("project_id", "period", name="uq_ps_scope"),
    )

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id = Column(
        String,
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    period = Column(String, nullable=False)  # 'overall'|'monthly'|'weekly'
    total_tasks = Column(Integer, nullable=False, server_default=text("0"))
    labeled_tasks = Column(Integer, nullable=False, server_default=text("0"))
    annotations_count = Column(Integer, nullable=False, server_default=text("0"))
    generations_count = Column(Integer, nullable=False, server_default=text("0"))
    response_generations_count = Column(
        Integer, nullable=False, server_default=text("0")
    )
    # Status='completed' subset of response_generations_count. Added 2026-05-20
    # so the projects-list progress mix can read it without re-running the
    # live aggregation on every list render.
    completed_response_generations_count = Column(
        Integer, nullable=False, server_default=text("0")
    )
    evaluation_pairs_count = Column(
        Integer, nullable=False, server_default=text("0")
    )
    available_models = Column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    computed_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self):
        return (
            f"<ProjectSummary(project={self.project_id}, period={self.period}, "
            f"tasks={self.total_tasks}, eval_pairs={self.evaluation_pairs_count})>"
        )


class JobStatus(str, Enum):
    """Lifecycle states for async export/import jobs (issue #158).

    Stored as a plain ``String`` column guarded by a ``CheckConstraint`` rather
    than a DB-native enum, so adding a state later is a code change, not a
    fragile ``ALTER TYPE`` migration.
    """

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class ExportJob(Base):
    """Async project-export job (issue #158).

    A worker streams the export into S3-compatible object storage via multipart
    upload; the client polls status and downloads via a presigned URL. Moving the
    bulk data plane off the API request thread is what lets exports scale past the
    pod's memory ceiling (the OOMKill incident that motivated this work).
    """

    __tablename__ = "export_jobs"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id = Column(
        String,
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # Who requested it — used for the status/download authz check.
    requested_by = Column(
        String, ForeignKey("users.id"), nullable=False, index=True
    )
    # Export format: json | flat_csv | label_studio | txt | comprehensive.
    format = Column(String, nullable=False)
    # Optional task-id subset for a selected/filtered export (json only); NULL
    # means a whole-project export. Lets the async path serve what the old
    # synchronous /tasks/bulk-export endpoint did.
    task_ids = Column(JSONB, nullable=True)
    status = Column(String, nullable=False, server_default="pending")
    # Storage key of the finished artifact; NULL until the upload starts.
    object_key = Column(String, nullable=True)
    byte_size = Column(BigInteger, nullable=True)
    progress = Column(Integer, nullable=False, server_default=text("0"))
    error_message = Column(Text, nullable=True)
    celery_task_id = Column(String, nullable=True)
    created_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # When the job last changed, so its completion time once it is final.
    # clock_timestamp(), not now(): the worker streams the whole job inside
    # one transaction, and now() is the start of that transaction, which put
    # the completion of a 529 s export about 1 s after its creation.
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.clock_timestamp(),
        nullable=False,
    )
    # When the stored artifact (and its presigned download) is no longer valid.
    expires_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed')",
            name="ck_export_jobs_status",
        ),
        CheckConstraint(
            "progress >= 0 AND progress <= 100",
            name="ck_export_jobs_progress_range",
        ),
    )

    def __repr__(self):
        return (
            f"<ExportJob(id={self.id}, project={self.project_id}, "
            f"format={self.format}, status={self.status})>"
        )


class ImportJob(Base):
    """Async project-import job (issue #158).

    Inverts ``ExportJob``: the client uploads the artifact to object storage
    first (so ``object_key`` is set at creation), then a worker downloads it,
    stream-parses, and batch-inserts — keeping import memory O(batch) instead of
    O(file). ``project_id`` is nullable because the comprehensive-format import
    *creates* its target project, so the id isn't known when the job is queued.
    """

    __tablename__ = "import_jobs"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id = Column(
        String,
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    )
    requested_by = Column(
        String, ForeignKey("users.id"), nullable=False, index=True
    )
    # Detected during parsing (nested label-studio vs. flat comprehensive).
    format = Column(String, nullable=True)
    status = Column(String, nullable=False, server_default="pending")
    # Client uploads the file before the job row is created, so this is required.
    # For cloud imports this holds the key in the CUSTOMER bucket instead.
    object_key = Column(String, nullable=False)
    # Set for cloud imports (file pulled from an org storage connection instead
    # of our own object storage). SET NULL on connection delete keeps the job
    # history row alive while marking the source as removed.
    source_connection_id = Column(
        String,
        ForeignKey("org_storage_connections.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    # Owning org for a create-new (comprehensive) import, taken from the
    # request's org context (migration 103). NULL = no org context, the worker
    # falls back to the importer's first active membership.
    organization_id = Column(
        String,
        ForeignKey("organizations.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Optional group of ``organization_id`` the created project is attached
    # through (migration 111). Deliberately no FK: a group deleted while the
    # job is queued must fail the import, never widen it to org-wide (a SET
    # NULL would). The worker re-validates group, org and role.
    organization_group_id = Column(String, nullable=True)
    byte_size = Column(BigInteger, nullable=True)
    progress = Column(Integer, nullable=False, server_default=text("0"))
    error_message = Column(Text, nullable=True)
    # Statistics summary (created_* counters) returned to the client on success.
    result = Column(JSONB, nullable=True)
    celery_task_id = Column(String, nullable=True)
    created_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # When the job last changed, so its completion time once it is final.
    # clock_timestamp(), not now(): the worker streams the whole job inside
    # one transaction, and now() is the start of that transaction, which put
    # the completion of a long import next to its creation, as it did for exports.
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.clock_timestamp(),
        nullable=False,
    )
    expires_at = Column(DateTime(timezone=True), nullable=True)
    # Import provenance (migration 147, ``shared/import_provenance.py``).
    # SHA-256 of the payload bytes the worker downloaded, hex.
    payload_sha256 = Column(String(64), nullable=True, index=True)
    # Where the payload came from and what it was imported as: payload hash
    # and size, source (upload or storage connection, object key, file
    # name), target, import options, and the caller's declared manifest.
    source_manifest = Column(JSONB, nullable=True)
    # SHA-256 over payload hash, target and the options that shape the
    # result; equal keys mean the same import. NULL for a merge preview,
    # which writes nothing and is never matched.
    idempotency_key = Column(String(64), nullable=True, index=True)
    # Set when this job was a no-op: an identical import (same
    # idempotency_key) had already completed, so nothing was written.
    duplicate_of_job_id = Column(
        String,
        ForeignKey("import_jobs.id", ondelete="SET NULL"),
        nullable=True,
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed')",
            name="ck_import_jobs_status",
        ),
        CheckConstraint(
            "progress >= 0 AND progress <= 100",
            name="ck_import_jobs_progress_range",
        ),
    )

    def __repr__(self):
        return (
            f"<ImportJob(id={self.id}, project={self.project_id}, "
            f"status={self.status})>"
        )


class ImportJobTask(Base):
    """A task an import job wrote: one it created or one it added rows to
    (migration 147, ``shared/import_provenance.py``). A repeated import is a
    no-op only while every task linked to the earlier import still exists,
    so the link deliberately has no foreign key to ``tasks``: deleting a
    task leaves its link behind, and that missing task makes the repeat
    import again."""

    __tablename__ = "import_job_tasks"

    import_job_id = Column(
        String,
        ForeignKey("import_jobs.id", ondelete="CASCADE"),
        primary_key=True,
    )
    task_id = Column(String, primary_key=True)


class ProjectPurgeJob(Base):
    """Background purge of a soft-deleted project (migration 140).

    A purge deletes the project's tasks and everything hanging off them in
    short batches on a worker (``project_purge.run_project_purge_job``); a
    large project needs minutes, far beyond the API's 15 s statement timeout.
    ``project_id`` has no foreign key on purpose: the row outlives the project
    and is the record of who destroyed it and what that removed.
    """

    __tablename__ = "project_purge_jobs"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id = Column(String, nullable=False, index=True)
    project_title = Column(String, nullable=True)
    requested_by = Column(
        String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    status = Column(String, nullable=False, server_default="pending")
    progress = Column(Integer, nullable=False, server_default=text("0"))
    error_message = Column(Text, nullable=True)
    # Deleted row counts ({"tasks": n, "task_evaluations": n, ...}).
    result = Column(JSONB, nullable=True)
    celery_task_id = Column(String, nullable=True)
    created_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Bumped by every batch, so a job without progress for a while is dead.
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.clock_timestamp(),
        nullable=False,
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed')",
            name="ck_project_purge_jobs_status",
        ),
        CheckConstraint(
            "progress >= 0 AND progress <= 100",
            name="ck_project_purge_jobs_progress_range",
        ),
    )

    def __repr__(self):
        return (
            f"<ProjectPurgeJob(id={self.id}, project={self.project_id}, "
            f"status={self.status})>"
        )


# --------------------------------------------------------------------------- #
# Compliance records (migration 145, core 2.57)
#
# Persistence and generic CRUD are platform (``routers/compliance_records.py``,
# rules in ``compliance_records``); what a suite, threshold or verdict means,
# the assessment workflow and the scoring belong to the overlay that writes the
# rows. Findings reference analysis runs and estimates by id only: those tables
# are not part of this migration, so the columns carry no foreign key yet.
# --------------------------------------------------------------------------- #


def _sql_in(column: str, values) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


class ComplianceAssessment(Base):
    """One assessment of a system (or of a project's systems) under a
    requirement catalog version.

    ``suites`` and ``thresholds`` (default and chosen per requirement) are
    whatever the catalog says; the platform only stores them, fixes them at
    the registration (``compliance_records.REGISTRATION_LOCKED_FIELDS``) and
    records ``thresholds_hash``. The target is ``system_model_id`` (a system
    under test), ``project_id`` (a project whose generations are assessed)
    and/or ``release_id`` (a benchmark release; no foreign key until that
    table exists). Assessments are evidence: after the registration they are
    withdrawn, not deleted.
    """

    __tablename__ = "compliance_assessments"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    organization_id = Column(
        String,
        ForeignKey("organizations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    title = Column(String(300), nullable=False)
    status = Column(
        String(32),
        nullable=False,
        default=compliance_records.ASSESSMENT_DRAFT,
        server_default=compliance_records.ASSESSMENT_DRAFT,
    )
    catalog_version = Column(String(64), nullable=True)
    suites = Column(JSONB, nullable=False, default=list, server_default=text("'[]'"))
    thresholds = Column(JSONB, nullable=False, default=dict, server_default=text("'{}'"))
    thresholds_hash = Column(String(64), nullable=True)
    system_model_id = Column(
        String, ForeignKey("llm_models.id", ondelete="SET NULL"), nullable=True, index=True
    )
    project_id = Column(
        String, ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # Benchmark release; plain id until the releases table exists.
    release_id = Column(String, nullable=True, index=True)
    supersedes_id = Column(
        String,
        ForeignKey("compliance_assessments.id", ondelete="SET NULL"),
        nullable=True,
    )
    contamination_suspected = Column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )
    limitations_text = Column(Text, nullable=True)
    registered_at = Column(DateTime(timezone=True), nullable=True)
    attested_at = Column(DateTime(timezone=True), nullable=True)
    # Who attested (migration 168): the user and, when they acted through an
    # access key, that key. Stamped by ``compliance_records.transition_assessment``
    # together with ``attested_at``; NULL for attestations before 168.
    attested_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    attested_by_key_id = Column(
        String, ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True
    )
    created_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_by_key_id = Column(
        String, ForeignKey("api_keys.id", ondelete="SET NULL"), nullable=True
    )
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    __table_args__ = (
        CheckConstraint(
            _sql_in("status", compliance_records.ASSESSMENT_STATUSES),
            name="ck_compliance_assessments_status",
        ),
    )

    def __repr__(self):
        return f"<ComplianceAssessment(id={self.id}, status={self.status})>"


class ComplianceSuiteRun(Base):
    """One execution of one suite (id and version) for an assessment.

    Records what went in (``submission_ids``, ``evaluation_run_ids``,
    ``analysis_run_ids``, ``parameters`` and their hashes) and how it ran.
    A finished run (``succeeded``, ``failed``, ``cancelled``) and its findings
    are read-only.
    """

    __tablename__ = "compliance_suite_runs"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    assessment_id = Column(
        String,
        ForeignKey("compliance_assessments.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    suite_id = Column(String(100), nullable=False)
    suite_version = Column(String(64), nullable=True)
    status = Column(
        String(32),
        nullable=False,
        default=compliance_records.SUITE_RUN_QUEUED,
        server_default=compliance_records.SUITE_RUN_QUEUED,
    )
    parameters = Column(JSONB, nullable=False, default=dict, server_default=text("'{}'"))
    submission_ids = Column(JSONB, nullable=False, default=list, server_default=text("'[]'"))
    evaluation_run_ids = Column(
        JSONB, nullable=False, default=list, server_default=text("'[]'")
    )
    # Analysis runs (statistics engine); ids only, no foreign key yet.
    analysis_run_ids = Column(
        JSONB, nullable=False, default=list, server_default=text("'[]'")
    )
    inputs_hash = Column(String(128), nullable=True)
    judge_config_hash = Column(String(128), nullable=True)
    code_version = Column(String(128), nullable=True)
    celery_task_id = Column(String, nullable=True)
    log_object_key = Column(String(1024), nullable=True)
    error = Column(Text, nullable=True)
    started_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)
    created_by = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    __table_args__ = (
        CheckConstraint(
            _sql_in("status", compliance_records.SUITE_RUN_STATUSES),
            name="ck_compliance_suite_runs_status",
        ),
        # Target of the findings' composite key, so a finding's
        # assessment_id always equals its suite run's.
        UniqueConstraint("id", "assessment_id", name="uq_compliance_suite_runs_id_assessment"),
    )

    def __repr__(self):
        return f"<ComplianceSuiteRun(id={self.id}, suite={self.suite_id}, status={self.status})>"


class ComplianceFinding(Base):
    """One result of a suite run: a requirement, a metric (or contrast), its
    scope, the figure with its interval, the threshold it was judged against
    and the verdict.

    ``value``, ``ci_low`` and ``ci_high`` are double precision, so an estimate
    is stored exactly as computed. ``analysis_run_id`` and
    ``analysis_estimate_id`` name the analysis run and the estimate the
    finding was derived from (ids only, no foreign key yet); ``system_key``
    names the system the finding is about when a run covers several.
    ``assessment_id`` is denormalised for listing and is tied to the suite
    run's by a composite foreign key.
    """

    __tablename__ = "compliance_findings"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    suite_run_id = Column(String, nullable=False, index=True)
    # Indexed through ix_compliance_findings_assessment_requirement.
    assessment_id = Column(String, nullable=False)
    requirement_ref = Column(String(200), nullable=False)
    metric = Column(String(200), nullable=False)
    system_key = Column(String(255), nullable=True)
    scope = Column(JSONB, nullable=False, default=dict, server_default=text("'{}'"))
    n_tasks = Column(Integer, nullable=True)
    n_runs = Column(Integer, nullable=True)
    value = Column(Float(precision=53), nullable=True)
    ci_low = Column(Float(precision=53), nullable=True)
    ci_high = Column(Float(precision=53), nullable=True)
    ci_level = Column(Float(precision=53), nullable=True)
    ci_method = Column(String(64), nullable=True)
    threshold = Column(JSONB, nullable=True)
    verdict = Column(String(32), nullable=False)
    baseline = Column(JSONB, nullable=True)
    details = Column(JSONB, nullable=True)
    analysis_run_id = Column(String, nullable=True, index=True)
    analysis_estimate_id = Column(String, nullable=True, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    __table_args__ = (
        sa.ForeignKeyConstraint(
            ["suite_run_id", "assessment_id"],
            ["compliance_suite_runs.id", "compliance_suite_runs.assessment_id"],
            ondelete="CASCADE",
            name="fk_compliance_findings_suite_run",
        ),
        CheckConstraint(
            _sql_in("verdict", compliance_records.VERDICTS),
            name="ck_compliance_findings_verdict",
        ),
        CheckConstraint(
            "ci_level IS NULL OR (ci_level > 0 AND ci_level < 1)",
            name="ck_compliance_findings_ci_level",
        ),
        CheckConstraint(
            "ci_low IS NULL OR ci_high IS NULL OR ci_low <= ci_high",
            name="ck_compliance_findings_ci_order",
        ),
        CheckConstraint(
            "(n_tasks IS NULL OR n_tasks >= 0) AND (n_runs IS NULL OR n_runs >= 0)",
            name="ck_compliance_findings_counts",
        ),
        Index(
            "ix_compliance_findings_assessment_requirement",
            "assessment_id",
            "requirement_ref",
        ),
    )

    def __repr__(self):
        return f"<ComplianceFinding(id={self.id}, metric={self.metric}, verdict={self.verdict})>"


class AnalysisRun(Base):
    """One run of the analysis engine over a project (migration 146).

    A run is the audit record of a statistical analysis of a variant
    experiment: the spec as submitted and normalized (every inference
    convention filled in) with its hash, the frame snapshot it read (content
    hash, the Parquet object in storage under ``analysis/``, its SHA-256 and
    size), the engine version, the numeric library versions and the workers'
    lockfile hash, and what happened (status, per-fit summaries, warnings,
    timings). Its estimates are the ``analysis_estimates`` rows. Same frame,
    same normalized spec and same engine version give bit-identical
    estimates. Rows cascade with the project; nothing edits a finished run.
    """

    __tablename__ = "analysis_runs"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id = Column(
        String, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    created_by = Column(
        String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    name = Column(String(200), nullable=False)
    status = Column(String(20), nullable=False, server_default="pending")
    spec = Column(JSONB, nullable=False)
    normalized_spec = Column(JSONB, nullable=False)
    spec_hash = Column(String(64), nullable=False, index=True)
    spec_version = Column(Integer, nullable=False)
    engine_version = Column(String(32), nullable=False)
    # Filled by the worker.
    frame_hash = Column(String(64), nullable=True)
    frame_object_key = Column(String, nullable=True)
    frame_sha256 = Column(String(64), nullable=True)
    frame_bytes = Column(BigInteger, nullable=True)
    frame_rows = Column(Integer, nullable=True)
    # {"observations", "designs", "units", "tasks", "systems", "parse_failures",
    # "rows_in_filter"}
    frame_counts = Column(JSONB, nullable=True)
    # {"python", "numpy", "pandas", "scipy", "statsmodels", "pyarrow"}
    library_versions = Column(JSONB, nullable=True)
    lockfile_sha256 = Column(String(64), nullable=True)
    # Reserved for resampling estimators; None for the closed-form ones.
    seed = Column(BigInteger, nullable=True)
    # What the run read besides its own project (migration 148), resolved by
    # the worker: {"projects": [ids of a cross-project frame], "lookups":
    # [{"id", "project_id", "name", "version", "content_hash", "row_count"}]}
    resolved_inputs = Column(JSONB, nullable=True)
    fits = Column(JSONB, nullable=True)
    warnings = Column(JSONB, nullable=True)
    timings = Column(JSONB, nullable=True)
    # One identity record per code measure the frame computed (migration
    # 149): kind, ref, version, hash (and the coder's code hash and owner,
    # the pattern set hash, the coding project and system of a judge code),
    # the missing count and the recorded validation the run accepted.
    codes = Column(JSONB, nullable=True)
    estimates_count = Column(Integer, nullable=False, server_default=text("0"))
    error_message = Column(Text, nullable=True)
    celery_task_id = Column(String, nullable=True)
    created_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed')",
            name="ck_analysis_runs_status",
        ),
        Index("ix_analysis_runs_project_created", "project_id", "created_at"),
    )

    @staticmethod
    def input_projects(normalized_spec, project_id: str) -> list:
        """The further projects a run of ``project_id`` reads, in spec
        order: those of ``inputs.projects`` and the owners of the stored
        lookup tables it joins, without ``project_id`` itself."""
        spec = normalized_spec or {}
        ids = [p["project_id"] for p in (spec.get("inputs") or {}).get("projects") or []]
        ids += [
            lk["table"]["project_id"]
            for lk in spec.get("lookups") or []
            if (lk.get("table") or {}).get("project_id")
        ]
        return [pid for pid in dict.fromkeys(ids) if pid != project_id]

    @classmethod
    def reads_project(cls, project_id: str):
        """SQL condition: the run's spec reads ``project_id`` as an input
        project or through one of its lookup tables."""
        return sa.or_(
            cls.normalized_spec.contains({"inputs": {"projects": [{"project_id": project_id}]}}),
            cls.normalized_spec.contains({"lookups": [{"table": {"project_id": project_id}}]}),
        )

    def __repr__(self):
        return (
            f"<AnalysisRun(id={self.id}, project={self.project_id}, "
            f"status={self.status})>"
        )


class AnalysisEstimate(Base):
    """One estimate of an analysis run (migration 146): a contrast of an
    estimand in one scope (pooled, or one level of the ``by`` columns), with
    its interval, p-value, equivalence tests, multiplicity adjustments and
    the conventions it was computed under. ``position`` is the engine's
    deterministic output order."""

    __tablename__ = "analysis_estimates"

    id = Column(BigInteger, primary_key=True, autoincrement=True)
    run_id = Column(
        String, ForeignKey("analysis_runs.id", ondelete="CASCADE"), nullable=False
    )
    position = Column(Integer, nullable=False)
    estimand_id = Column(String(200), nullable=False)
    contrast_id = Column(Text, nullable=True)
    estimator = Column(String(32), nullable=False)
    kind = Column(String(16), nullable=False, server_default="linear")
    outcome = Column(String(100), nullable=False)
    scope = Column(Text, nullable=False)
    scope_values = Column(JSONB, nullable=True)
    # ok | degenerate | negative_variance | not_estimable | error
    status = Column(String(32), nullable=False)
    message = Column(Text, nullable=True)
    estimate = Column(Float, nullable=True)
    std_error = Column(Float, nullable=True)
    statistic = Column(Float, nullable=True)
    df = Column(Integer, nullable=True)
    p_value = Column(Float, nullable=True)
    null_value = Column(Float, nullable=True)
    ci_level = Column(Float, nullable=True)
    ci_lower = Column(Float, nullable=True)
    ci_upper = Column(Float, nullable=True)
    # Equivalence result of the first bound set; every set is in ``tost``.
    equivalent = Column(Boolean, nullable=True)
    tost = Column(JSONB, nullable=True)
    mde = Column(JSONB, nullable=True)
    ratio = Column(JSONB, nullable=True)
    # The first family (spec order) the estimate belongs to; every
    # membership with its adjusted p-value is in ``adjustments``.
    family = Column(String(200), nullable=True)
    p_adjusted = Column(Float, nullable=True)
    adjustments = Column(JSONB, nullable=True)
    n_obs = Column(Integer, nullable=True)
    n_clusters = Column(JSONB, nullable=True)
    k_params = Column(Integer, nullable=True)
    conventions = Column(JSONB, nullable=True)

    __table_args__ = (
        UniqueConstraint("run_id", "position", name="uq_analysis_estimates_run_position"),
        Index("ix_analysis_estimates_run_estimand", "run_id", "estimand_id"),
    )

    def __repr__(self):
        return (
            f"<AnalysisEstimate(run={self.run_id}, estimand={self.estimand_id}, "
            f"scope={self.scope}, status={self.status})>"
        )


class AnalysisFrameHash(Base):
    """A hash-only read of an analysis frame (migration 172).

    The worker builds the frame of a spec exactly as an analysis run does
    (:func:`analysis_jobs.service.read_frame`) but fits and stores nothing;
    ``frame_hash`` is the hash the same spec would record on a run over the
    same data, so a caller can tell that the data changed (for example
    answers were parsed again) before it decides to reuse an earlier run.
    The row also records the spec hash, the engine version and the frame's
    counts. It is not an analysis run: no estimates, no stored frame, not
    listed with the runs. Rows cascade with the project.
    """

    __tablename__ = "analysis_frame_hashes"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id = Column(
        String, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    created_by = Column(
        String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    status = Column(String(20), nullable=False, server_default="pending")
    spec = Column(JSONB, nullable=False)
    normalized_spec = Column(JSONB, nullable=False)
    spec_hash = Column(String(64), nullable=False)
    spec_version = Column(Integer, nullable=False)
    engine_version = Column(String(32), nullable=False)
    # Filled by the worker.
    frame_hash = Column(String(64), nullable=True)
    frame_rows = Column(Integer, nullable=True)
    frame_counts = Column(JSONB, nullable=True)
    resolved_inputs = Column(JSONB, nullable=True)
    codes = Column(JSONB, nullable=True)
    warnings = Column(JSONB, nullable=True)
    error_message = Column(Text, nullable=True)
    celery_task_id = Column(String, nullable=True)
    created_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    completed_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed')",
            name="ck_analysis_frame_hashes_status",
        ),
        Index("ix_analysis_frame_hashes_project_created", "project_id", "created_at"),
    )


class AnalysisLookupTable(Base):
    """One version of a named lookup table of a project (migration 148).

    Analysis specs join lookup tables onto their frames by key columns
    (``lookups`` with ``table: {name, version}``), for example a coding per
    system, offence and group derived from another project. Every upload of
    a name is its next version and a version never changes, so a spec that
    names a version (and optionally its ``content_hash``) always reads the
    same rows. ``columns`` lists the column names, ``rows`` the rows as lists
    in that order; ``content_hash`` is
    :func:`analysis.lookups.lookup_hash` of both. Rows cascade with the
    project.
    """

    __tablename__ = "analysis_lookup_tables"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id = Column(
        String, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    name = Column(String(100), nullable=False)
    version = Column(Integer, nullable=False)
    description = Column(Text, nullable=True)
    columns = Column(JSONB, nullable=False)
    rows = Column(JSONB, nullable=False)
    row_count = Column(Integer, nullable=False)
    content_hash = Column(String(64), nullable=False)
    created_by = Column(
        String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint("version >= 1", name="ck_analysis_lookup_tables_version"),
        UniqueConstraint(
            "project_id", "name", "version", name="uq_analysis_lookup_tables_version"
        ),
        Index("ix_analysis_lookup_tables_project_name", "project_id", "name"),
    )

    def __repr__(self):
        return (
            f"<AnalysisLookupTable(project={self.project_id}, name={self.name}, "
            f"version={self.version})>"
        )


class CodingProject(Base):
    """A project made from a sample of another project's answers so they can
    be coded (migration 149).

    The coding project itself is an ordinary project: each task shows one
    answer (``data.answer``) and context copied from its task, the label
    config is the coding scheme, annotations are human codes and a judge
    system's generations are automatic codes. Each task records its source
    in ``tasks.meta.coding``; this row records how the sample was drawn
    (seed, size, filters, candidate count and the hash of the drawn
    generation ids), what text the tasks show and which task data keys were
    copied. ``project_id`` is the coding project and cascades with it; the
    source link is cleared when the source project goes.
    """

    __tablename__ = "coding_projects"

    project_id = Column(
        String, ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    source_project_id = Column(
        String, ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    # "answer" (the full response) or {"field": "<control name>"}
    answer_source = Column(JSONB, nullable=False)
    context_fields = Column(JSONB, nullable=False)
    # {"seed", "size", "filters": {...}, "candidates", "drawn", "hash"}
    sample = Column(JSONB, nullable=False)
    coding_version = Column(Integer, nullable=False)
    created_by = Column(
        String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    def __repr__(self):
        return (
            f"<CodingProject(project={self.project_id}, "
            f"source={self.source_project_id})>"
        )


class CodeValidation(Base):
    """Agreement of one code with the human codes of a coding project
    (migration 149).

    The worker computes the automatic code of every coding task (a text
    pattern code, a coder plugin, or a judge system's generations on the
    coding project), compares it with the human codes of ``control`` and
    stores the agreement in ``metrics`` (Cohen's kappa, observed and chance
    agreement, precision, recall and F1 per category, the confusion matrix,
    agreement per coder and between coders) and the per-task codes in
    ``items``. ``code_hash`` is the identity hash of the validated code
    (``analysis.codes.code_identity``); an analysis run accepts a code
    measure's validation only for that hash. ``kappa`` and the counts are
    copied out of ``metrics`` for listings. Rows cascade with the coding
    project; nothing edits a finished validation.
    """

    __tablename__ = "code_validations"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    project_id = Column(
        String, ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
    )
    source_project_id = Column(
        String, ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_by = Column(
        String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    name = Column(String(200), nullable=False)
    status = Column(String(20), nullable=False, server_default="pending")
    control = Column(String(200), nullable=False)
    code = Column(JSONB, nullable=False)
    normalized_code = Column(JSONB, nullable=False)
    code_kind = Column(String(20), nullable=False)
    # Filled by the worker (a coder's hash is only known where it runs).
    code_ref = Column(String(300), nullable=True)
    code_version = Column(String(100), nullable=True)
    code_hash = Column(String(64), nullable=True, index=True)
    identity = Column(JSONB, nullable=True)
    # {"value_map": {...}, "missing": "category" | "exclude"}
    options = Column(JSONB, nullable=False)
    coding_version = Column(Integer, nullable=False)
    metrics = Column(JSONB, nullable=True)
    items = Column(JSONB, nullable=True)
    n_items = Column(Integer, nullable=True)
    n_compared = Column(Integer, nullable=True)
    kappa = Column(Float, nullable=True)
    observed_agreement = Column(Float, nullable=True)
    warnings = Column(JSONB, nullable=True)
    error_message = Column(Text, nullable=True)
    celery_task_id = Column(String, nullable=True)
    created_at = Column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'running', 'completed', 'failed')",
            name="ck_code_validations_status",
        ),
        Index("ix_code_validations_project_created", "project_id", "created_at"),
    )

    def __repr__(self):
        return (
            f"<CodeValidation(id={self.id}, project={self.project_id}, "
            f"status={self.status})>"
        )


class BugReport(Base):
    """A problem report sent from inside the app ("Report a problem").

    - ``reporter_id``: the signed-in reporter (SET NULL when the account is
      deleted, so the report itself survives); null for a report sent
      without a session, which may carry ``contact_email`` instead.
    - ``title`` / ``description`` / ``expected``: what the reporter wrote.
    - ``context``: the technical context the browser attached and the
      server completed (page path, browser, versions, recent errors and
      failed requests, ...), already reduced by ``bug_reports.clean_context``
      to the keys and sizes it allows.
    - ``screenshot_key``: the optional screenshot in object storage (durable
      ``bug_reports/`` prefix), served only to superadmins.
    - ``status``: ``pending`` (waiting for delivery), ``delivered`` (an
      issue exists, ``issue_url``), ``failed`` (``delivery_error``) or
      ``stored`` (no delivery target configured, the report is only kept).
    - ``delivery_claimed_at``: set while a worker runs a delivery attempt
      (migration 202), so a second send of the report retries later instead
      of running at the same time; a claim older than
      ``bug_reports.CLAIM_TIMEOUT`` has expired.

    Platform owns the table (migration 160); delivery lives in
    ``services/shared/bug_reports.py``.
    """

    __tablename__ = "bug_reports"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()))
    reporter_id = Column(String, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    contact_email = Column(String(254), nullable=True)
    title = Column(String(200), nullable=False)
    description = Column(Text, nullable=False)
    expected = Column(Text, nullable=True)
    context = Column(JSONB, nullable=False, default=dict, server_default=sa.text("'{}'::jsonb"))
    screenshot_key = Column(String, nullable=True)
    screenshot_content_type = Column(String(64), nullable=True)
    screenshot_size = Column(Integer, nullable=True)
    status = Column(String(16), nullable=False, default="pending", server_default="pending")
    delivery_attempts = Column(Integer, nullable=False, default=0, server_default="0")
    delivery_error = Column(Text, nullable=True)
    delivery_claimed_at = Column(DateTime(timezone=True), nullable=True)
    issue_url = Column(String, nullable=True)
    issue_number = Column(Integer, nullable=True)
    delivered_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'delivered', 'failed', 'stored')",
            name="ck_bug_reports_status",
        ),
        Index("ix_bug_reports_created", "created_at"),
        Index("ix_bug_reports_status_created", "status", "created_at"),
        Index("ix_bug_reports_reporter", "reporter_id"),
    )

    def __repr__(self):
        return f"<BugReport(id={self.id}, status={self.status})>"


class ProviderBatch(Base):
    """One job on a provider's Batch API (OpenAI ``/v1/batches``, Anthropic
    Message Batches) holding the requests of runs in ``execution_mode``
    ``batch`` (migration 208, ``provider_batches.py``).

    ``id`` is the provider's batch id. ``credential`` is the API key the job
    was submitted with, encrypted like stored keys and cleared once the job
    has ended and its results are read.
    """

    __tablename__ = "provider_batches"

    id = Column(String, primary_key=True)
    provider = Column(String(32), nullable=False)
    endpoint = Column(String(64), nullable=False)
    model = Column(String, nullable=True)
    status = Column(String(32), nullable=False, default="submitted", server_default="submitted")
    provider_status = Column(String(32), nullable=True)
    credential = Column(Text, nullable=True)
    credential_fingerprint = Column(String(64), nullable=False)
    request_count = Column(Integer, nullable=False, default=0, server_default="0")
    input_file_id = Column(String, nullable=True)
    error = Column(Text, nullable=True)
    submitted_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    checked_at = Column(DateTime(timezone=True), nullable=True)
    ended_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "status IN ('submitted', 'ended')", name="ck_provider_batches_status"
        ),
        Index("ix_provider_batches_status", "status"),
    )


class ProviderBatchRequest(Base):
    """One provider call of a run in ``execution_mode`` ``batch``.

    The call's request body waits as ``pending`` until the beat sweep
    submits it to the provider's Batch API (``submitted``), and holds the
    answer (``succeeded``) or why there is none (``errored``, ``expired``,
    ``canceled``) once the job ended. The cell or trial that made the call
    is then sent again (``redispatch``) and reads the answer instead of
    calling the provider. ``call_key`` identifies the call within its run:
    the cell or trial (``scope_key``), the judge it belongs to (``label``),
    the request and how often the cell sent the same request before.
    """

    __tablename__ = "provider_batch_requests"

    id = Column(String, primary_key=True, default=lambda: uuid.uuid4().hex)
    call_key = Column(String(64), nullable=False)
    run_kind = Column(String(16), nullable=False)
    run_id = Column(String, nullable=False)
    scope_key = Column(String, nullable=False)
    label = Column(String, nullable=False, default="", server_default="")
    provider = Column(String(32), nullable=False)
    endpoint = Column(String(64), nullable=False)
    model = Column(String, nullable=False)
    body = Column(JSONB, nullable=True)
    credential = Column(Text, nullable=True)
    credential_fingerprint = Column(String(64), nullable=False)
    redispatch = Column(JSONB, nullable=False)
    status = Column(String(16), nullable=False, default="pending", server_default="pending")
    batch_id = Column(
        String, ForeignKey("provider_batches.id", ondelete="SET NULL"), nullable=True
    )
    result = Column(JSONB, nullable=True)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    submitted_at = Column(DateTime(timezone=True), nullable=True)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    # The cell or trial read the stored answer (or its error) itself.
    read_at = Column(DateTime(timezone=True), nullable=True)
    # A failure that was raised once; a later call with the same key asks
    # the provider again.
    consumed_at = Column(DateTime(timezone=True), nullable=True)
    redispatched_at = Column(DateTime(timezone=True), nullable=True)
    replay_group = Column(String, nullable=True)
    settled_at = Column(DateTime(timezone=True), nullable=True)
    # How often a job failed for the provider's capacity and the request went
    # back to pending, and when it may be submitted again.
    capacity_retries = Column(Integer, nullable=False, default=0, server_default="0")
    submit_after = Column(DateTime(timezone=True), nullable=True)
    # The claim of the job submission that took the request (migration
    # 215): set, with ``status`` submitted and no ``batch_id``, before the
    # provider is called, so no sweep submits the request twice while the
    # job is created, and kept once the job is recorded
    # (provider_batches.reconcile_claimed finds the job of a lost record).
    submission_key = Column(String(64), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'submitted', 'succeeded', 'errored', 'expired', 'canceled')",
            name="ck_provider_batch_requests_status",
        ),
        CheckConstraint(
            "run_kind IN ('evaluation', 'generation')",
            name="ck_provider_batch_requests_run_kind",
        ),
        Index("ix_provider_batch_requests_call_key", "call_key"),
        Index("ix_provider_batch_requests_run", "run_kind", "run_id"),
        Index("ix_provider_batch_requests_status", "status"),
        Index("ix_provider_batch_requests_batch", "batch_id"),
    )
