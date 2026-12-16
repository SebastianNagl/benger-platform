"""
Notification Service for BenGER (canonical, shared).

This service handles:
1. Creating and managing notifications
2. Role-based notification distribution
3. User preference management
4. Notification cleanup and archival

This module is the single source of truth for ``NotificationService`` and the
``notify_*`` helpers. It used to exist as two divergent copies:

* ``services/api/services/email/notification_service.py`` — the full ORM
  implementation (this code): writes via ``Notification(...)`` + ``db.add``,
  gates the in-app channel on the user's ``UserNotificationPreference``, and
  exposes the recipient-resolution / preference / cleanup surface.
* ``services/workers/notification_service.py`` — a 198-line raw-SQL stub that
  ``INSERT``ed via ``CAST(:type AS notificationtype)`` and did **not** gate
  in_app on preferences (it always inserted a row for every recipient).

Both now re-export from here. **Behavior change for workers**: worker-triggered
notifications now go through the ORM path and therefore *respect the in_app
preference* — a recipient with ``in_app_enabled = False`` for that type no
longer gets an in-app row (previously they always did). The raw-SQL
"bypass the enum NAME" rationale is moot: ``Notification.type`` uses
``values_callable`` so the ORM writes the lowercase enum *value*, identical to
what the old ``CAST`` produced.

Optional dependencies (``email_service``, ``celery_client``, ``email_validation``)
are imported defensively below so the module loads in both the api container
(where all three resolve) and the workers container (where ``celery_client``
and ``email_validation`` are absent — the email-dispatch path degrades to a
logged warning while the in-app commit still succeeds).
"""

import logging
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Union

import sqlalchemy as sa
from sqlalchemy import and_, cast, desc
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from account_activation import DEFAULT_MAIL_LANGUAGE, mail_language_for
from models import (
    Notification,
    NotificationType,
    OrganizationMembership,
    OrganizationRole,
    User,
    UserNotificationPreference,
)
from notification_texts import localized_notification
from notification_events import publish_new_notifications

logger = logging.getLogger(__name__)

# Channel flags for a type the user never saved a preference for. Types not
# listed here keep the general rule: in-app on, email opt-in. A new human
# grading of your own submission is worth an email by default. The AI grading
# sources fire on every submission or benchmark run, so both of their channels
# are opt-in.
_DEFAULT_CHANNELS: Dict[str, bool] = {"in_app": True, "email": False}
_DEFAULT_CHANNELS_BY_TYPE: Dict[str, Dict[str, bool]] = {
    NotificationType.EVALUATION_RECEIVED_HUMAN.value: {"in_app": True, "email": True},
    NotificationType.EVALUATION_RECEIVED_IMMEDIATE.value: {"in_app": False, "email": False},
    NotificationType.EVALUATION_RECEIVED_BATCH.value: {"in_app": False, "email": False},
    # A teacher released a held-back grading: as worth an email as a human
    # grading, and sent once per release, never per AI run.
    NotificationType.EVALUATION_RELEASED.value: {"in_app": True, "email": True},
    # A fellow participant graded the submission (peer review): personal
    # feedback like a human grading, so both channels start on.
    NotificationType.PEER_FEEDBACK_RECEIVED.value: {"in_app": True, "email": True},
    # A returned submission asks the author to act (hand in again).
    NotificationType.SUBMISSION_RETURNED.value: {"in_app": True, "email": True},
}


def _service_account_ids(db: Session, user_ids) -> set:
    """The ids among ``user_ids`` that belong to access-key service accounts
    (machine users that must never be notified). Empty on any failure, so a
    lookup problem never blocks a notification."""
    ids = [str(u) for u in (user_ids or []) if u]
    if not ids:
        return set()
    try:
        rows = (
            db.query(User.id)
            .filter(User.id.in_(ids), User.is_service_account.is_(True))
            .all()
        )
        return {str(r[0]) for r in rows}
    except Exception:
        return set()


def _recipient_languages(db: Session, user_ids) -> Dict[str, str]:
    """Each recipient's language for the stored notification text
    (``mail_language_for``: the user's preference, German by default). No
    user column stores a language yet, so without one every recipient gets
    the default and no query is made. Empty on any failure."""
    if not hasattr(User, "language_preference"):
        return {}
    ids = [str(u) for u in (user_ids or []) if u]
    if not ids:
        return {}
    try:
        users = db.query(User).filter(User.id.in_(ids)).all()
        return {str(u.id): mail_language_for(u) for u in users}
    except Exception:
        return {}


def default_channels(notification_type: Union[NotificationType, str]) -> Dict[str, bool]:
    """Channel flags that apply when the user has no stored preference row."""
    type_value = getattr(notification_type, "value", notification_type)
    return dict(_DEFAULT_CHANNELS_BY_TYPE.get(type_value, _DEFAULT_CHANNELS))


def check_notification_type_enum_drift(db: Session) -> List[str]:
    """Compare the Python NotificationType enum against the Postgres
    `notificationtype` enum labels and return any values that exist in
    the Python enum but not in Postgres.

    A drift here would have silently broken notifications for that type
    — `create_notification` catches `invalid input value for enum`,
    logs, rolls back, and returns []. The caller endpoint returns 200
    and the user never sees that the notification was dropped. Run this
    on startup and log a CRITICAL for any missing value so the gap is
    visible in logs before a real user hits it.
    """
    try:
        rows = db.execute(
            sa.text(
                "SELECT enumlabel FROM pg_enum "
                "JOIN pg_type ON pg_enum.enumtypid = pg_type.oid "
                "WHERE pg_type.typname = 'notificationtype'"
            )
        ).fetchall()
        db_values = {r[0] for r in rows}
    except Exception as e:
        logger.warning(
            f"Could not introspect notificationtype enum (skipping drift check): {e}"
        )
        return []

    python_values = {m.value for m in NotificationType}
    missing_in_db = sorted(python_values - db_values)
    if missing_in_db:
        logger.error(
            "🚨 NotificationType drift: %d value(s) exist in code but not in the "
            "Postgres `notificationtype` enum: %s. Notifications of these types "
            "will silently fail until an `ALTER TYPE notificationtype ADD VALUE` "
            "migration runs. See e.g. alembic/versions/034_add_korrektur_assigned_"
            "notification_type.py for the pattern.",
            len(missing_in_db),
            missing_in_db,
        )
    return missing_in_db


# Import email service (with fallback if not available)
try:
    from email_service import send_notification_email

    EMAIL_SERVICE_AVAILABLE = True
except ImportError:
    logger.warning("Email service not available")
    EMAIL_SERVICE_AVAILABLE = False

    async def send_notification_email(*args, **kwargs):
        return False

# Celery client for dispatching email-send tasks to the workers. Imported
# at module level (not inside the function) so unit tests can patch
# `notification_service.get_celery_app` without depending on import side
# effects. Tolerates absence so the module still loads in trimmed envs.
#
# In the api container `celery_client.get_celery_app` resolves. In the workers
# container there is no `celery_client` module, but `celery` itself is
# installed and a fully-configured app is already bound to `current_app`, so we
# fall back to that — this keeps worker-side email dispatch working (it was
# previously done via a bare `from celery import current_app` in the worker's
# own NotificationService copy). Only when neither is importable do we degrade
# to a raising stub, which the dispatch site catches and logs.
try:
    from celery_client import get_celery_app
except ImportError:
    try:
        from celery import current_app as _celery_current_app

        def get_celery_app():
            return _celery_current_app
    except ImportError:
        def get_celery_app():
            raise RuntimeError("no celery app available — email dispatch disabled")


# Import Project model for project-based notifications
try:
    pass

    PROJECT_MODEL_AVAILABLE = True
except ImportError:
    logger.warning("Project model not available - falling back to Task model")
    PROJECT_MODEL_AVAILABLE = False


class NotificationService:
    """Service for managing notifications and user preferences"""

    @staticmethod
    def create_notification(
        db: Session,
        user_ids: List[str],
        notification_type: Union[NotificationType, str],
        title: str,
        message: str,
        data: Optional[Dict] = None,
        organization_id: Optional[str] = None,
    ) -> List[Notification]:
        """
        Create notifications for specified users

        Args:
            db: Database session
            user_ids: List of user IDs to notify
            notification_type: Type of notification
            title: Notification title
            message: Notification message
            data: Additional context data (task_id, etc.)
            organization_id: Associated organization ID

        Returns:
            List of created notification objects
        """
        # Convert string to enum if needed, and get the string value
        if isinstance(notification_type, str):
            try:
                notification_type_enum = NotificationType(notification_type)
                notification_type_str = notification_type  # Already a string
            except ValueError:
                logger.error(f"❌ Invalid notification type string: {notification_type}")
                return []
        elif isinstance(notification_type, NotificationType):
            notification_type_enum = notification_type
            notification_type_str = notification_type.value
        else:
            logger.error(f"❌ Invalid notification type: {notification_type}")
            return []

        logger.info(f"🔔 CREATE_NOTIFICATION: Starting notification creation")  # noqa: F541
        logger.info(f"  📝 Type: {notification_type_str} (enum: {notification_type_enum})")
        logger.info(f"  📝 Title: {title}")
        logger.info(f"  👥 User IDs count: {len(user_ids)}")
        logger.info(f"  🏢 Organization: {organization_id}")

        notifications = []
        # Recipients who turned in-app off but email on. The settings page
        # lets a user pick email alone, so they get the email without a row.
        email_only_data: List[Dict] = []

        # Access-key service accounts get neither rows nor emails.
        service_ids = _service_account_ids(db, user_ids)
        if service_ids:
            user_ids = [u for u in user_ids if u not in service_ids]

        # The stored title and message, which the emails show as they are,
        # are written in each recipient's language (notification_texts);
        # the caller's text stays where the catalog cannot render it.
        languages = _recipient_languages(db, user_ids)
        localized: Dict[str, Optional[tuple]] = {}

        def texts_for(user_id: str) -> tuple:
            language = languages.get(str(user_id), DEFAULT_MAIL_LANGUAGE)
            if language not in localized:
                localized[language] = localized_notification(
                    notification_type_str, data, language
                )
            return localized[language] or (title, message)

        for user_id in user_ids:
            user_title, user_message = texts_for(user_id)
            # In-app channel: only insert a notifications row when in_app is enabled.
            if not NotificationService._user_wants_channel(db, user_id, notification_type_str, "in_app"):
                if NotificationService._user_wants_channel(db, user_id, notification_type_str, "email"):
                    logger.info(f"  📧 Email only for user {user_id} (in_app disabled)")
                    email_only_data.append(
                        {
                            "id": None,
                            "user_id": user_id,
                            "type": notification_type_str,
                            "title": user_title,
                            "message": user_message,
                            "data": data or {},
                        }
                    )
                else:
                    logger.info(f"  ⏭️ Skipping user {user_id} (in_app disabled)")
                continue

            logger.info(f"  ✅ Creating notification for user {user_id}")
            notification = Notification(
                id=str(uuid.uuid4()),
                user_id=user_id,
                organization_id=organization_id,
                type=notification_type_str,
                title=user_title,
                message=user_message,
                data=data or {},
            )

            db.add(notification)
            notifications.append(notification)
            logger.debug(f"    Added notification {notification.id} to session")

        logger.info(f"📊 Prepared {len(notifications)} notifications for commit")

        try:
            logger.info("💾 Committing notifications to database...")
            db.commit()
            logger.info(
                f"✅ Successfully committed {len(notifications)} notifications of type {notification_type}"
            )

            # Extract notification data before detachment to avoid DetachedInstanceError
            notification_data = [
                {
                    "id": n.id,
                    "user_id": n.user_id,
                    "type": n.type,
                    "title": n.title,
                    "message": n.message,
                    "data": n.data,
                }
                for n in notifications
            ] + email_only_data
        except Exception as e:
            logger.error(f"Failed to create notifications: {e}")
            db.rollback()
            # If it's an enum constraint violation, provide a helpful error message
            if "invalid input value for enum" in str(e).lower():
                logger.error(
                    f"Database enum constraint violation for notification type '{notification_type}'. "
                    f"Please ensure the database enum includes this value by running migrations."
                )
            return []

        # Wake the recipients' open notification streams (best effort; a
        # stream that misses this finds the rows on its periodic check).
        # Email-only entries carry no row (id None).
        publish_new_notifications(d["user_id"] for d in notification_data if d["id"] is not None)

        # Dispatch email sends to a Celery worker. The worker opens its own
        # DB session, hydrates a minimal Notification per recipient, and
        # calls SendGrid synchronously. Previously this was
        # `asyncio.create_task(_send_email_notifications(db, ...))` which
        # (a) handed the request-scoped `db` to a fire-and-forget task and
        # (b) blocked the API event loop on sync `requests.post()` per
        # recipient. The fan-out from notify_project_created (every org
        # member + every superadmin) wedged the only API replica on
        # 2026-05-18.
        if EMAIL_SERVICE_AVAILABLE and notification_data:
            try:
                get_celery_app().send_task(
                    "emails.send_notification_batch",
                    args=[notification_data],
                )
            except Exception as e:
                # Never let an email-dispatch failure surface to the caller;
                # the in-app notification already committed above.
                logger.warning(f"Failed to enqueue notification emails: {e}")

        return notifications

    @staticmethod
    def get_notification_recipients(
        db: Session, event_type: Union[NotificationType, str], context: Dict
    ) -> List[str]:
        """
        Determine who should receive notifications based on event type and context

        Args:
            db: Database session
            event_type: Type of notification event
            context: Event context (task_id, organization_id, user_id, etc.)

        Returns:
            List of user IDs who should receive the notification
        """
        # Convert string to enum if needed
        if isinstance(event_type, str):
            try:
                event_type_enum = NotificationType(event_type)
            except ValueError:
                logger.error(f"Invalid notification type string: {event_type}")
                return []
        else:
            event_type_enum = event_type

        logger.info(f"📋 GET_RECIPIENTS: Determining recipients for {event_type_enum}")
        logger.info(f"  📝 Context: {context}")

        recipients = []

        if event_type_enum in [
            NotificationType.LLM_GENERATION_COMPLETED,
            NotificationType.ANNOTATION_COMPLETED,
            NotificationType.EVALUATION_COMPLETED,
            NotificationType.EVALUATION_FAILED,
            NotificationType.DATA_UPLOAD_COMPLETED,
        ]:
            # Notify task creator and relevant admins
            if context.get("task_id"):
                task_creator_id = NotificationService._get_task_creator(db, context["task_id"])
                if task_creator_id:
                    recipients.append(task_creator_id)

        elif event_type_enum == NotificationType.MEMBER_JOINED:
            # Notify org admins
            if context.get("organization_id"):
                recipients.extend(
                    NotificationService._get_org_admin_recipients(db, context["organization_id"])
                )

        elif event_type_enum in [
            NotificationType.ORGANIZATION_INVITATION_SENT,
            NotificationType.ORGANIZATION_INVITATION_ACCEPTED,
        ]:
            # Notify org admins, plus the group's admins for a group-scoped
            # invitation (they run the group's members).
            if context.get("organization_id"):
                recipients.extend(
                    NotificationService._get_org_admin_recipients(db, context["organization_id"])
                )
            if context.get("organization_group_id"):
                recipients.extend(
                    NotificationService._get_group_admin_recipients(
                        db, context["organization_group_id"]
                    )
                )

        elif event_type_enum in [
            NotificationType.SYSTEM_ALERT,
            NotificationType.ERROR_OCCURRED,
        ]:
            # Notify all admins
            recipients.extend(NotificationService._get_admin_recipients(db))

        elif event_type_enum in [
            NotificationType.LLM_GENERATION_FAILED,
            NotificationType.MODEL_API_KEY_INVALID,
            NotificationType.LONG_RUNNING_OPERATION_UPDATE,
            NotificationType.API_QUOTA_WARNING,
        ]:
            # These are typically user-specific notifications - recipients determined by caller
            pass

        elif event_type_enum in [
            NotificationType.SYSTEM_MAINTENANCE,
            NotificationType.PERFORMANCE_ALERT,
        ]:
            # Notify all admins for system-wide issues
            recipients.extend(NotificationService._get_admin_recipients(db))

        elif event_type_enum == NotificationType.SECURITY_ALERT:
            # Security alerts are typically user-specific - recipients determined by caller
            pass

        elif event_type_enum in [
            NotificationType.PROJECT_CREATED,
            NotificationType.PROJECT_COMPLETED,
            NotificationType.PROJECT_DELETED,
            NotificationType.PROJECT_ARCHIVED,
            NotificationType.PROJECT_PUBLISHED,
        ]:
            # Notify organization members when project events occur
            logger.info(f"  📌 Processing {event_type} notification")
            logger.debug(f"Processing {event_type} notification with context: {context}")
            if context.get("organization_id"):
                logger.info(
                    f"  🏢 Looking up organization members for org: {context['organization_id']}"
                )
                # Get all members of the organization. When the project is
                # attached via a GROUP (context carries organization_group_id),
                # fan out to that group's members + the org's ORG_ADMINs only —
                # the other groups must not learn about the project.
                membership_query = db.query(OrganizationMembership).filter(
                    OrganizationMembership.organization_id == context["organization_id"]
                )
                group_id = context.get("organization_group_id")
                if group_id is None and context.get("project_id"):
                    # Derive the attachment's group here (single place) so
                    # every PROJECT_* producer is covered without threading
                    # the group through each call site.
                    from org_groups import resolve_project_group_for_org

                    group_id = resolve_project_group_for_org(
                        db, context["project_id"], context["organization_id"]
                    )
                if group_id:
                    from models import OrganizationGroupMembership
                    from sqlalchemy import or_ as _or

                    membership_query = membership_query.filter(
                        _or(
                            OrganizationMembership.role == OrganizationRole.ORG_ADMIN,
                            OrganizationMembership.user_id.in_(
                                db.query(OrganizationGroupMembership.user_id).filter(
                                    OrganizationGroupMembership.group_id == str(group_id)
                                )
                            ),
                        )
                    )
                memberships = membership_query.all()
                org_members = [m.user_id for m in memberships]
                logger.info(f"  👥 Found {len(org_members)} organization members")
                recipients.extend(org_members)
                if group_id:
                    # The group's admins hold admin powers on the group's
                    # projects whatever their org role.
                    recipients.extend(
                        NotificationService._get_group_admin_recipients(db, group_id)
                    )
            else:
                logger.warning(f"  ⚠️ No organization_id in context for {event_type}")

            # Also notify all superadmins for project events (they need visibility into all projects)
            # This ensures superadmins are aware of all project activity across the system
            logger.info("  👑 Getting superadmin recipients...")
            superadmins = NotificationService._get_admin_recipients(db)
            logger.info(f"  👑 Found {len(superadmins)} superadmins")
            recipients.extend(superadmins)

        # Remove duplicates and return
        unique_recipients = list(set(recipients))
        logger.info(f"✅ GET_RECIPIENTS: Returning {len(unique_recipients)} unique recipients")
        return unique_recipients

    @staticmethod
    def _get_admin_recipients(db: Session) -> List[str]:
        """Get all system administrators"""
        logger.debug("    Looking up superadmins...")
        admins = db.query(User).filter(User.is_superadmin == True).all()  # noqa: E712
        admin_ids = [admin.id for admin in admins]
        logger.debug(
            f"    Found {len(admin_ids)} superadmins: {admin_ids[:3]}..."
            if len(admin_ids) > 3
            else f"    Found {len(admin_ids)} superadmins: {admin_ids}"
        )
        return admin_ids

    @staticmethod
    def _get_org_admin_recipients(db: Session, organization_id: str) -> List[str]:
        """Get organization administrators"""
        memberships = (
            db.query(OrganizationMembership)
            .filter(
                and_(
                    OrganizationMembership.organization_id == organization_id,
                    OrganizationMembership.role == OrganizationRole.ORG_ADMIN,
                )
            )
            .all()
        )
        return [membership.user_id for membership in memberships]

    @staticmethod
    def _get_group_admin_recipients(db: Session, group_id: str) -> List[str]:
        """The admins of an organization group (group role ORG_ADMIN with an
        active org membership, ``org_groups.build_select_group_admin_ids``)."""
        from org_groups import build_select_group_admin_ids

        return [
            str(user_id)
            for user_id in db.execute(build_select_group_admin_ids(group_id))
            .scalars()
            .all()
        ]

    @staticmethod
    def _get_task_creator(db: Session, task_id: str) -> Optional[str]:
        return None  # Cannot get task creator from removed task system

    @staticmethod
    def _user_wants_channel(
        db: Session,
        user_id: str,
        notification_type: Union[NotificationType, str],
        channel: str,
    ) -> bool:
        """Check whether a specific channel ('in_app' or 'email') is enabled
        for the given notification type.

        Default when no preference row exists: ``default_channels`` (in-app
        on, email off, unless the type overrides it). Email is otherwise
        opt-in: users turn it on per type via the settings page. Existing rows
        still win regardless of channel.
        """
        if isinstance(notification_type, NotificationType):
            type_value = notification_type.value
        elif isinstance(notification_type, str):
            type_value = notification_type
        else:
            return False

        preference = (
            db.query(UserNotificationPreference)
            .filter(
                and_(
                    UserNotificationPreference.user_id == user_id,
                    UserNotificationPreference.notification_type == type_value,
                )
            )
            .first()
        )
        if preference is None:
            return bool(default_channels(type_value).get(channel, False))
        if channel == "in_app":
            return bool(preference.in_app_enabled)
        if channel == "email":
            return bool(preference.email_enabled)
        return False

    @staticmethod
    def _user_wants_notification(
        db: Session, user_id: str, notification_type: Union[NotificationType, str]
    ) -> bool:
        """Back-compat: returns True if EITHER channel is enabled.

        Callers that need per-channel routing should call _user_wants_channel
        directly. This shim keeps existing in-app dispatch sites working.
        """
        return (
            NotificationService._user_wants_channel(db, user_id, notification_type, "in_app")
            or NotificationService._user_wants_channel(db, user_id, notification_type, "email")
        )

    @staticmethod
    def get_user_notifications(
        db: Session,
        user_id: str,
        limit: int = 50,
        offset: int = 0,
        unread_only: bool = False,
    ) -> List[Notification]:
        """
        Get notifications for a user

        Args:
            db: Database session
            user_id: User ID
            limit: Maximum number of notifications to return
            offset: Pagination offset
            unread_only: If True, only return unread notifications

        Returns:
            List of notifications
        """
        query = db.query(Notification).filter(Notification.user_id == user_id)

        if unread_only:
            query = query.filter(Notification.is_read == False)  # noqa: E712

        notifications = (
            query.order_by(desc(Notification.created_at)).offset(offset).limit(limit).all()
        )
        return notifications

    @staticmethod
    def get_unread_count(db: Session, user_id: str) -> int:
        """Get count of unread notifications for a user"""
        count = (
            db.query(Notification)
            .filter(and_(Notification.user_id == user_id, Notification.is_read == False))  # noqa: E712
            .count()
        )
        return count

    @staticmethod
    def mark_notification_read(db: Session, notification_id: str, user_id: str) -> bool:
        """
        Mark a notification as read

        Args:
            db: Database session
            notification_id: Notification ID
            user_id: User ID (for security check)

        Returns:
            True if notification was marked as read, False otherwise
        """
        notification = (
            db.query(Notification)
            .filter(and_(Notification.id == notification_id, Notification.user_id == user_id))
            .first()
        )

        if notification:
            notification.is_read = True
            notification.updated_at = datetime.utcnow()
            db.commit()
            return True
        return False

    @staticmethod
    def mark_all_read(db: Session, user_id: str) -> int:
        """
        Mark all notifications as read for a user

        Args:
            db: Database session
            user_id: User ID

        Returns:
            Number of notifications marked as read
        """
        count = (
            db.query(Notification)
            .filter(and_(Notification.user_id == user_id, Notification.is_read == False))  # noqa: E712
            .update({"is_read": True, "updated_at": datetime.utcnow()})
        )
        db.commit()
        return count

    @staticmethod
    def get_user_preferences(db: Session, user_id: str) -> Dict[str, Dict[str, bool]]:
        """Per-type preferences as `{type: {enabled, in_app, email}}`.

        `enabled` is `True` iff at least one channel is on (back-compat for
        consumers that just want a master toggle). The two channel flags are
        the actual source of truth.
        """
        preferences = (
            db.query(UserNotificationPreference)
            .filter(UserNotificationPreference.user_id == user_id)
            .all()
        )
        # Defaults: in-app on, email off, except where default_channels
        # overrides a type. Users change them from the settings page.
        pref_map: Dict[str, Dict[str, bool]] = {}
        for nt in NotificationType:
            channels = default_channels(nt.value)
            pref_map[nt.value] = {
                "enabled": channels["in_app"] or channels["email"],
                "in_app": channels["in_app"],
                "email": channels["email"],
            }
        for pref in preferences:
            in_app = bool(pref.in_app_enabled)
            email = bool(pref.email_enabled)
            pref_map[pref.notification_type] = {
                "enabled": in_app or email,
                "in_app": in_app,
                "email": email,
            }
        return pref_map

    @staticmethod
    def update_user_preferences(
        db: Session,
        user_id: str,
        preferences: Dict[str, Any],
    ) -> bool:
        """Update preferences. Accepts both the new shape
        `{type: {enabled, in_app, email}}` and the legacy `{type: bool}`.

        Legacy bool means "set both channels to that value" (matches the
        prior behaviour so older callers keep working).
        """
        try:
            for notification_type_str, value in preferences.items():
                try:
                    notification_type = NotificationType(notification_type_str)
                except ValueError:
                    logger.warning(f"Invalid notification type: {notification_type_str}")
                    continue

                if isinstance(value, dict):
                    in_app_enabled = bool(value.get("in_app", value.get("enabled", True)))
                    email_enabled = bool(value.get("email", value.get("enabled", True)))
                else:
                    in_app_enabled = bool(value)
                    email_enabled = bool(value)

                preference = (
                    db.query(UserNotificationPreference)
                    .filter(
                        and_(
                            UserNotificationPreference.user_id == user_id,
                            UserNotificationPreference.notification_type == notification_type.value,
                        )
                    )
                    .first()
                )

                if preference:
                    preference.email_enabled = email_enabled
                    preference.in_app_enabled = in_app_enabled
                    preference.updated_at = datetime.utcnow()
                else:
                    preference = UserNotificationPreference(
                        id=str(uuid.uuid4()),
                        user_id=user_id,
                        notification_type=notification_type.value,
                        email_enabled=email_enabled,
                        in_app_enabled=in_app_enabled,
                    )
                    db.add(preference)

            db.commit()
            return True
        except Exception as e:
            logger.error(f"Error updating user preferences: {e}")
            db.rollback()
            return False

    @staticmethod
    async def _send_email_notifications(db: Session, notification_data: List[Dict]):
        """Send email notifications for users who have email enabled

        Args:
            db: Database session
            notification_data: List of dictionaries with notification data (to avoid DetachedInstanceError)
        """
        # Import email validation
        try:
            from email_validation import is_valid_email
        except ImportError:
            logger.warning("Email validation module not available")

            # Fallback to basic validation
            def is_valid_email(email):
                return "@" in email and "." in email

        for notif_dict in notification_data:
            try:
                # Get user information
                user = db.query(User).filter(User.id == notif_dict["user_id"]).first()
                if not user or not user.email:
                    continue

                # Validate email address before attempting to send
                if not is_valid_email(user.email):
                    logger.warning(f"Skipping notification for user {user.id} - invalid email")
                    continue

                # Check if user wants email notifications for this type
                if not NotificationService._user_wants_email_notification(
                    db, user.id, notif_dict["type"]
                ):
                    continue

                # Create a simple object-like structure for the email service
                class NotificationData:
                    def __init__(self, data):
                        self.__dict__.update(data)

                notification_obj = NotificationData(notif_dict)

                # Send email notification
                await send_notification_email(
                    user_email=user.email,
                    notification=notification_obj,
                    context={"user_name": user.name},
                )

            except Exception as e:
                logger.error(
                    f"Failed to send email for notification {notif_dict.get('id', 'unknown')}: {e}"
                )

    @staticmethod
    def _user_wants_email_notification(
        db: Session, user_id: str, notification_type: NotificationType
    ) -> bool:
        """Back-compat shim — defers to the unified per-channel check."""
        return NotificationService._user_wants_channel(
            db, user_id, notification_type, "email"
        )

    @staticmethod
    def cleanup_notifications(db: Session, older_than_days: int = 30) -> int:
        """
        Clean up old notifications

        Args:
            db: Database session
            older_than_days: Delete notifications older than this many days

        Returns:
            Number of notifications deleted
        """
        cutoff_date = datetime.utcnow() - timedelta(days=older_than_days)

        count = db.query(Notification).filter(Notification.created_at < cutoff_date).delete()

        db.commit()
        logger.info(f"Deleted {count} old notifications")
        return count

    @staticmethod
    def mark_notifications_read_bulk(db: Session, user_id: str, notification_ids: List[str]) -> int:
        """
        Mark multiple notifications as read in a single operation

        Args:
            db: Database session
            user_id: User ID (for security check)
            notification_ids: List of notification IDs to mark as read

        Returns:
            Number of notifications marked as read
        """
        count = (
            db.query(Notification)
            .filter(
                and_(
                    Notification.id.in_(notification_ids),
                    Notification.user_id == user_id,
                    Notification.is_read == False,  # noqa: E712
                )
            )
            .update(
                {"is_read": True, "updated_at": datetime.utcnow()},
                synchronize_session=False,
            )
        )

        db.commit()
        logger.info(f"Marked {count} notifications as read for user {user_id}")
        return count

    @staticmethod
    def delete_notifications_bulk(db: Session, user_id: str, notification_ids: List[str]) -> int:
        """
        Delete multiple notifications in a single operation

        Args:
            db: Database session
            user_id: User ID (for security check)
            notification_ids: List of notification IDs to delete

        Returns:
            Number of notifications deleted
        """
        count = (
            db.query(Notification)
            .filter(
                and_(
                    Notification.id.in_(notification_ids),
                    Notification.user_id == user_id,
                )
            )
            .delete(synchronize_session=False)
        )

        db.commit()
        logger.info(f"Deleted {count} notifications for user {user_id}")
        return count

    @staticmethod
    def get_notification_groups(
        db: Session, user_id: str, group_by: str = "type", limit: int = 50
    ) -> Dict[str, List[Notification]]:
        """
        Get notifications grouped by specified criteria

        Args:
            db: Database session
            user_id: User ID
            group_by: Grouping criteria ("type", "date", "organization")
            limit: Maximum notifications per group

        Returns:
            Dictionary of grouped notifications
        """
        notifications = (
            db.query(Notification)
            .filter(Notification.user_id == user_id)
            .order_by(desc(Notification.created_at))
            .limit(limit * 10)
            .all()
        )

        groups = {}

        for notification in notifications:
            if group_by == "type":
                key = notification.type.value
            elif group_by == "date":
                key = notification.created_at.strftime("%Y-%m-%d")
            elif group_by == "organization":
                key = notification.organization_id or "personal"
            else:
                key = "ungrouped"

            if key not in groups:
                groups[key] = []

            if len(groups[key]) < limit:
                groups[key].append(notification)

        return groups

    @staticmethod
    def get_notification_summary(db: Session, user_id: str, days: int = 7) -> Dict[str, any]:
        """
        Get notification summary for a user over specified days

        Args:
            db: Database session
            user_id: User ID
            days: Number of days to analyze

        Returns:
            Summary statistics
        """
        cutoff_date = datetime.utcnow() - timedelta(days=days)

        # Total notifications
        total_notifications = (
            db.query(Notification)
            .filter(
                and_(
                    Notification.user_id == user_id,
                    Notification.created_at >= cutoff_date,
                )
            )
            .count()
        )

        # Unread notifications
        unread_notifications = (
            db.query(Notification)
            .filter(
                and_(
                    Notification.user_id == user_id,
                    Notification.created_at >= cutoff_date,
                    Notification.is_read == False,  # noqa: E712
                )
            )
            .count()
        )

        # Notifications by type
        type_counts = {}
        type_results = (
            db.query(Notification.type, sa.func.count(Notification.id).label("count"))
            .filter(
                and_(
                    Notification.user_id == user_id,
                    Notification.created_at >= cutoff_date,
                )
            )
            .group_by(Notification.type)
            .all()
        )

        for type_result in type_results:
            type_counts[type_result.type.value] = type_result.count

        return {
            "total_notifications": total_notifications,
            "unread_notifications": unread_notifications,
            "read_notifications": total_notifications - unread_notifications,
            "notifications_by_type": type_counts,
            "period_days": days,
            "summary_generated_at": datetime.utcnow().isoformat(),
        }


# Convenience functions for creating specific notification types

# ==============================================
# Project-based notification functions
# ==============================================


def notify_project_created(
    db: Session,
    project_id: str,
    project_title: str,
    creator_name: str,
    organization_id: str,
    creator_id: Optional[str] = None,
):
    """Notify about project creation.

    The creator is left out of the recipients: they already get the success
    toast of the action itself.
    """
    import logging

    logger = logging.getLogger(__name__)

    logger.info(f"🔔 NOTIFICATION: Starting notify_project_created")  # noqa: F541
    logger.info(f"  📝 Project ID: {project_id}")
    logger.info(f"  📝 Project Title: {project_title}")
    logger.info(f"  👤 Creator: {creator_name}")
    logger.info(f"  🏢 Organization ID: {organization_id}")

    try:
        # Ensure we're working with a fresh session and primitive values
        # The parameters passed in are already primitive values, not ORM objects
        logger.debug(
            f"notify_project_created called with project_id={project_id}, org_id={organization_id}"
        )

        # Get recipients within the same session
        logger.info("📋 Getting notification recipients...")
        recipients = NotificationService.get_notification_recipients(
            db,
            NotificationType.PROJECT_CREATED.value,
            {"organization_id": organization_id, "project_id": project_id},
        )
        if creator_id and recipients:
            recipients = [r for r in recipients if str(r) != str(creator_id)]

        logger.info(
            f"✅ Found {len(recipients) if recipients else 0} recipients for project creation notification"
        )
        if recipients:
            logger.info(
                f"  👥 Recipient IDs: {recipients[:5]}..."
                if len(recipients) > 5
                else f"  👥 Recipient IDs: {recipients}"
            )

        if recipients:
            # All data is already primitive - no ORM objects being passed
            logger.info("📬 Creating notifications in database...")
            result = NotificationService.create_notification(
                db=db,
                user_ids=recipients,
                notification_type=NotificationType.PROJECT_CREATED.value,
                title=f"New Project Created: {project_title}",
                message=f"{creator_name} created a new project '{project_title}'",
                data={
                    "project_id": project_id,
                    "project_title": project_title,
                    "creator_name": creator_name,
                },
                organization_id=organization_id,
            )
            logger.info(
                f"✅ Notification creation result: {len(result) if result else 0} notifications created"
            )
            logger.info(
                f"✅ Project creation notification process completed for project {project_id}"
            )
        else:
            logger.warning(
                f"⚠️ No recipients found for project creation notification - organization_id: {organization_id}"
            )
    except Exception as e:
        logger.error(f"❌ Error in notify_project_created: {str(e)}", exc_info=True)
        # Don't raise - we don't want notification failures to break project creation
        # The caller should handle this gracefully


def notify_evaluation_completed(
    db: Session,
    task_id: str,
    task_name: str,
    model_name: str,
    evaluation_id: str,
    success: bool = True,
    error_message: str = None,
    organization_id: Optional[str] = None,
):
    """Notify about evaluation completion"""
    notification_type = (
        NotificationType.EVALUATION_COMPLETED if success else NotificationType.EVALUATION_FAILED
    )

    recipients = []  # Cannot get recipients from removed task system

    if not recipients:
        return

    title = f"Evaluation completed: {task_name}" if success else f"Evaluation failed: {task_name}"

    message = (
        f"Evaluation of model '{model_name}' on task '{task_name}' has completed successfully."
        if success
        else f"Evaluation of model '{model_name}' on task '{task_name}' failed: {error_message or 'Unknown error'}"
    )

    data = {
        "task_id": task_id,
        "task_name": task_name,
        "model_name": model_name,
        "evaluation_id": evaluation_id,
    }

    if error_message:
        data["error_message"] = error_message

    NotificationService.create_notification(
        db=db,
        user_ids=recipients,
        notification_type=notification_type,
        title=title,
        message=message,
        data=data,
        organization_id=organization_id,
    )


# ==============================================
# Grading notifications (to the annotator)
# ==============================================

_EVALUATION_RECEIVED_TYPE_BY_SOURCE = {
    "human": NotificationType.EVALUATION_RECEIVED_HUMAN,
    "immediate": NotificationType.EVALUATION_RECEIVED_IMMEDIATE,
    "batch": NotificationType.EVALUATION_RECEIVED_BATCH,
    "release": NotificationType.EVALUATION_RELEASED,
    "peer": NotificationType.PEER_FEEDBACK_RECEIVED,
}

# Stored title and message. The frontend shows its own translation
# (notifications.content.<type>) and falls back to these.
_EVALUATION_RECEIVED_TEXT = {
    "human": ("New grading", "A grader graded your submission in '{project_title}'."),
    "immediate": (
        "AI grading ready",
        "The AI grading of your submission in '{project_title}' is ready.",
    ),
    "batch": (
        "New AI evaluation",
        "An AI evaluation run graded your submissions in '{project_title}'.",
    ),
    "release": (
        "Grading released",
        "Your grading in '{project_title}' was released to you.",
    ),
    "peer": (
        "Peer feedback",
        "A fellow participant graded your submission in '{project_title}'. "
        "This grading does not count towards your grade.",
    ),
}


def annotator_ids_for_annotations(db: Session, annotation_ids) -> List[str]:
    """Distinct users who submitted the given annotations, sorted."""
    ids = [str(a) for a in (annotation_ids or []) if a]
    if not ids:
        return []

    from project_models import Annotation

    rows = (
        db.query(Annotation.completed_by)
        .filter(Annotation.id.in_(ids), Annotation.completed_by.isnot(None))
        .distinct()
        .all()
    )
    return sorted({str(row[0]) for row in rows})


def notify_evaluation_received(
    db: Session,
    *,
    source: str,
    project_id: str,
    recipient_ids,
    exclude_user_ids=(),
    task_id: Optional[str] = None,
    evaluation_id: Optional[str] = None,
) -> List[Notification]:
    """Tell annotators that a new grading of their submission arrived.

    ``source`` picks the notification type: ``human`` (a Korrektor saved a
    grade), ``immediate`` (the AI grading after a submission finished),
    ``batch`` (an evaluation run graded their annotations), ``release``
    (a teacher released a grading that was held back for review) or ``peer``
    (a fellow participant graded it in a project with peer review on; that
    grading is feedback and never counts as a grade). Each type is its
    own row in the notification settings with its own defaults (see
    ``default_channels``).

    Recipients are deduplicated, and ``exclude_user_ids`` (the grader, the
    user who started the run) are dropped. A recipient who still has an
    unread notice of the same type for the same project gets no new one:
    one pending notice per project per type until it is read, so a grader
    working through many tasks sends one email, not one per task. Never
    raises: a failed notification must not fail the grading that triggered
    it.
    """
    try:
        notification_type = _EVALUATION_RECEIVED_TYPE_BY_SOURCE.get(source)
        if notification_type is None:
            logger.error(f"notify_evaluation_received: unknown source {source!r}")
            return []

        excluded = {str(u) for u in (exclude_user_ids or ()) if u}
        recipients: List[str] = []
        for user_id in recipient_ids or ():
            if not user_id:
                continue
            user_id = str(user_id)
            if user_id in excluded or user_id in recipients:
                continue
            recipients.append(user_id)
        if not recipients:
            return []

        pending = {
            str(row[0])
            for row in db.query(Notification.user_id)
            .filter(
                Notification.user_id.in_(recipients),
                Notification.type == notification_type,
                Notification.is_read == False,  # noqa: E712
                cast(Notification.data, JSONB)["project_id"].astext == str(project_id),
            )
            .distinct()
            .all()
        }
        recipients = [user_id for user_id in recipients if user_id not in pending]
        if not recipients:
            return []

        from project_models import Project

        project = db.query(Project).filter(Project.id == project_id).first()
        project_title = getattr(project, "title", None) or ""
        title, message = _EVALUATION_RECEIVED_TEXT[source]

        return NotificationService.create_notification(
            db=db,
            user_ids=recipients,
            notification_type=notification_type,
            title=title,
            message=message.format(project_title=project_title),
            data={
                "project_id": project_id,
                "project_title": project_title,
                "project_kind": getattr(project, "kind", None),
                "task_id": task_id,
                "evaluation_id": evaluation_id,
                "source": source,
            },
        )
    except Exception as e:
        logger.error(
            f"notify_evaluation_received failed ({source}, project {project_id}): {e}",
            exc_info=True,
        )
        try:
            db.rollback()
        except Exception:
            pass
        return []


_SUBMISSION_RETURNED_TEXT = (
    "Submission returned",
    "Your submission in '{project_title}' was returned to you. Reason: {reason}",
)


def notify_submission_returned(
    db: Session,
    *,
    project_id: str,
    task_id: Optional[str],
    annotation_id: str,
    author_id: str,
    actor_id: Optional[str],
    reason: str,
) -> List[Notification]:
    """Tell an author that a project editor returned their submission.

    One notice per return (no dedupe: each return is its own event and
    carries its own reason). Nothing is sent when the editor returned their
    own submission. Never raises: the return is already committed, a failed
    notice must not turn it into an error.
    """
    try:
        if not author_id or str(author_id) == str(actor_id or ""):
            return []

        from project_models import Project

        project = db.query(Project).filter(Project.id == project_id).first()
        project_title = getattr(project, "title", None) or ""
        title, message = _SUBMISSION_RETURNED_TEXT
        return NotificationService.create_notification(
            db=db,
            user_ids=[str(author_id)],
            notification_type=NotificationType.SUBMISSION_RETURNED,
            title=title,
            message=message.format(project_title=project_title, reason=reason),
            data={
                "project_id": project_id,
                "project_title": project_title,
                "project_kind": getattr(project, "kind", None),
                "task_id": task_id,
                "annotation_id": annotation_id,
                "reason": reason,
            },
        )
    except Exception as e:
        logger.error(
            f"notify_submission_returned failed (project {project_id}, "
            f"annotation {annotation_id}): {e}",
            exc_info=True,
        )
        try:
            db.rollback()
        except Exception:
            pass
        return []


def notify_data_upload_completed(
    db: Session,
    task_id: str,
    task_name: str,
    uploader_id: str,
    filename: str,
    upload_count: int,
    organization_id: Optional[str] = None,
):
    """Notify about data upload completion"""
    recipients = [uploader_id]

    title = f"Data upload completed: {task_name}"
    message = f"Successfully uploaded {upload_count} items from '{filename}' to task '{task_name}'."

    NotificationService.create_notification(
        db=db,
        user_ids=recipients,
        notification_type=NotificationType.DATA_UPLOAD_COMPLETED,
        title=title,
        message=message,
        data={
            "task_id": task_id,
            "task_name": task_name,
            "filename": filename,
            "upload_count": upload_count,
        },
        organization_id=organization_id,
    )


def notify_organization_invitation_sent(
    db: Session,
    organization_id: str,
    organization_name: str,
    invitee_email: str,
    inviter_name: str,
    inviter_user_id: Optional[str] = None,
    organization_group_id: Optional[str] = None,
):
    """Notify organization admins about invitation sent (and the group's
    admins for a group-scoped one).

    ``inviter_user_id`` is stored with the name, so anonymizing the inviter
    finds the notice by id."""
    recipients = NotificationService.get_notification_recipients(
        db,
        NotificationType.ORGANIZATION_INVITATION_SENT,
        {
            "organization_id": organization_id,
            "organization_group_id": organization_group_id,
        },
    )

    title = f"Invitation sent to {invitee_email}"
    message = f"{inviter_name} sent an invitation to {invitee_email} to join {organization_name}."

    NotificationService.create_notification(
        db=db,
        user_ids=recipients,
        notification_type=NotificationType.ORGANIZATION_INVITATION_SENT,
        title=title,
        message=message,
        data={
            "organization_id": organization_id,
            "organization_name": organization_name,
            "invitee_email": invitee_email,
            "inviter_name": inviter_name,
            **({"inviter_user_id": inviter_user_id} if inviter_user_id else {}),
        },
        organization_id=organization_id,
    )


def notify_organization_invitation_accepted(
    db: Session,
    organization_id: str,
    organization_name: str,
    new_member_name: str,
    new_member_email: str,
    new_member_user_id: Optional[str] = None,
    organization_group_id: Optional[str] = None,
):
    """Notify organization admins about invitation acceptance (and the
    group's admins for a group-scoped one).

    ``new_member_user_id`` is stored with the name, so anonymizing the new
    member finds the notice by id."""
    recipients = NotificationService.get_notification_recipients(
        db,
        NotificationType.ORGANIZATION_INVITATION_ACCEPTED,
        {
            "organization_id": organization_id,
            "organization_group_id": organization_group_id,
        },
    )

    title = f"{new_member_name} joined {organization_name}"
    message = f"{new_member_name} ({new_member_email}) has accepted the invitation and joined {organization_name}."

    NotificationService.create_notification(
        db=db,
        user_ids=recipients,
        notification_type=NotificationType.ORGANIZATION_INVITATION_ACCEPTED,
        title=title,
        message=message,
        data={
            "organization_id": organization_id,
            "organization_name": organization_name,
            "new_member_name": new_member_name,
            "new_member_email": new_member_email,
            **({"new_member_user_id": new_member_user_id} if new_member_user_id else {}),
        },
        organization_id=organization_id,
    )


def notify_member_joined(
    db: Session,
    organization_id: str,
    organization_name: str,
    new_member_name: str,
    new_member_email: str,
):
    """Notify about new organization member"""
    recipients = NotificationService.get_notification_recipients(
        db, NotificationType.MEMBER_JOINED, {"organization_id": organization_id}
    )

    if recipients:
        NotificationService.create_notification(
            db=db,
            user_ids=recipients,
            notification_type=NotificationType.MEMBER_JOINED,
            title=f"New member joined {organization_name}",
            message=f"{new_member_name} ({new_member_email}) has joined your organization",
            data={
                "organization_id": organization_id,
                "organization_name": organization_name,
                "new_member_name": new_member_name,
                "new_member_email": new_member_email,
            },
            organization_id=organization_id,
        )


def notify_added_to_group(
    db: Session,
    user_id: str,
    organization_id: str,
    organization_name: str,
    group_id: str,
    group_name: str,
    group_role: str,
    added_by_name: str,
):
    """Tell an existing org member they were added to an organization group
    (a group-scoped invitation for someone who is already a member adds them
    straight away instead of mailing a token). In-app, MEMBER_JOINED type."""
    NotificationService.create_notification(
        db=db,
        user_ids=[str(user_id)],
        notification_type=NotificationType.MEMBER_JOINED,
        title=f"You were added to {group_name}",
        message=(
            f"{added_by_name} added you to the group {group_name} in "
            f"{organization_name} as {group_role}."
        ),
        data={
            # MEMBER_JOINED covers this event too; its own text says who
            # joined, this one who added you (notification_texts).
            "text_key": "member_added_to_group",
            "organization_id": organization_id,
            "organization_name": organization_name,
            "group_id": group_id,
            "group_name": group_name,
            "group_role": group_role,
            "added_by_name": added_by_name,
        },
        organization_id=organization_id,
    )


# Phase 3A: Extended notification helper functions


def notify_llm_generation_failed(
    db: Session,
    task_id: str,
    task_name: str,
    model_name: str,
    user_id: str,
    error_message: str,
    organization_id: Optional[str] = None,
):
    """Notify about LLM generation failure"""
    recipients = [user_id]

    title = f"LLM Generation Failed: {task_name}"
    message = f"LLM generation using '{model_name}' failed for task '{task_name}': {error_message}"

    NotificationService.create_notification(
        db=db,
        user_ids=recipients,
        notification_type=NotificationType.LLM_GENERATION_FAILED,
        title=title,
        message=message,
        data={
            "task_id": task_id,
            "task_name": task_name,
            "model_name": model_name,
            "error_message": error_message,
        },
        organization_id=organization_id,
    )


def notify_model_api_key_invalid(
    db: Session,
    user_id: str,
    model_provider: str,
    task_name: Optional[str] = None,
    task_id: Optional[str] = None,
):
    """Notify user about invalid API key"""
    recipients = [user_id]

    title = f"Invalid API Key: {model_provider}"
    message = f"Your {model_provider} API key is invalid or expired. Please update your API key in settings."

    data = {"model_provider": model_provider, "action_required": "update_api_key"}

    if task_name and task_id:
        message += f" This affected the task '{task_name}'."
        data.update({"task_id": task_id, "task_name": task_name})

    NotificationService.create_notification(
        db=db,
        user_ids=recipients,
        notification_type=NotificationType.MODEL_API_KEY_INVALID,
        title=title,
        message=message,
        data=data,
    )


def notify_long_running_task_update(
    db: Session,
    task_id: str,
    task_name: str,
    user_id: str,
    operation_type: str,
    progress_message: str,
    progress_percentage: Optional[int] = None,
    organization_id: Optional[str] = None,
):
    """Notify about long-running task progress"""
    recipients = [user_id]

    title = f"Task Progress: {task_name}"
    message = f"{operation_type} for '{task_name}': {progress_message}"

    data = {
        "task_id": task_id,
        "task_name": task_name,
        "operation_type": operation_type,
        "progress_message": progress_message,
    }

    if progress_percentage is not None:
        data["progress_percentage"] = progress_percentage
        message += f" ({progress_percentage}% complete)"

    NotificationService.create_notification(
        db=db,
        user_ids=recipients,
        notification_type=NotificationType.LONG_RUNNING_OPERATION_UPDATE,
        title=title,
        message=message,
        data=data,
        organization_id=organization_id,
    )


def notify_system_maintenance(
    db: Session,
    title: str,
    message: str,
    maintenance_start: Optional[str] = None,
    maintenance_end: Optional[str] = None,
    affected_services: Optional[List[str]] = None,
):
    """Notify all active users about system maintenance"""
    # Get all active users
    active_users = (
        db.query(User)
        .filter(
            User.is_active == True,  # noqa: E712
            User.is_service_account.is_(False),
        )
        .all()
    )
    recipients = [user.id for user in active_users]

    data = {"maintenance_type": "scheduled", "notification_level": "important"}

    if maintenance_start:
        data["maintenance_start"] = maintenance_start
    if maintenance_end:
        data["maintenance_end"] = maintenance_end
    if affected_services:
        data["affected_services"] = affected_services

    NotificationService.create_notification(
        db=db,
        user_ids=recipients,
        notification_type=NotificationType.SYSTEM_MAINTENANCE,
        title=title,
        message=message,
        data=data,
    )


def notify_security_alert(
    db: Session,
    user_id: str,
    alert_type: str,
    alert_message: str,
    severity: str = "medium",
    action_required: Optional[str] = None,
    additional_data: Optional[Dict[str, Any]] = None,
):
    """Notify user about security-related events"""
    recipients = [user_id]

    title = f"Security Alert: {alert_type}"
    message = alert_message

    data = {
        "alert_type": alert_type,
        "severity": severity,
        "timestamp": datetime.utcnow().isoformat(),
    }

    if action_required:
        data["action_required"] = action_required
        message += f" Action required: {action_required}"

    if additional_data:
        data.update(additional_data)

    NotificationService.create_notification(
        db=db,
        user_ids=recipients,
        notification_type=NotificationType.SECURITY_ALERT,
        title=title,
        message=message,
        data=data,
    )


def notify_api_quota_warning(
    db: Session,
    user_id: str,
    provider: str,
    usage_percentage: int,
    quota_limit: str,
    current_usage: str,
):
    """Notify user about approaching API quota limits"""
    recipients = [user_id]

    title = f"API Quota Warning: {provider}"
    message = f"Your {provider} API usage is at {usage_percentage}% of your quota limit. Current usage: {current_usage} of {quota_limit}."

    NotificationService.create_notification(
        db=db,
        user_ids=recipients,
        notification_type=NotificationType.API_QUOTA_WARNING,
        title=title,
        message=message,
        data={
            "provider": provider,
            "usage_percentage": usage_percentage,
            "quota_limit": quota_limit,
            "current_usage": current_usage,
            "action_required": "monitor_usage",
        },
    )


def notify_performance_alert(
    db: Session,
    alert_message: str,
    affected_service: str,
    severity: str = "medium",
    estimated_resolution: Optional[str] = None,
):
    """Notify administrators about system performance issues"""
    # Get all superadmins
    recipients = NotificationService._get_admin_recipients(db)

    title = f"Performance Alert: {affected_service}"
    message = alert_message

    data = {
        "affected_service": affected_service,
        "severity": severity,
        "alert_type": "performance",
        "timestamp": datetime.utcnow().isoformat(),
    }

    if estimated_resolution:
        data["estimated_resolution"] = estimated_resolution
        message += f" Estimated resolution: {estimated_resolution}"

    NotificationService.create_notification(
        db=db,
        user_ids=recipients,
        notification_type=NotificationType.PERFORMANCE_ALERT,
        title=title,
        message=message,
        data=data,
    )


# ==============================================
# PROJECT-BASED NOTIFICATION FUNCTIONS
# ==============================================


def notify_project_completed(
    db: Session,
    project_id: str,
    project_title: str,
    organization_id: str,
):
    """Notify about project completion"""
    recipients = NotificationService.get_notification_recipients(
        db,
        NotificationType.PROJECT_COMPLETED,
        {"organization_id": organization_id, "project_id": project_id},
    )

    title = f"Project Completed: {project_title}"
    message = f"Project '{project_title}' has been completed"

    NotificationService.create_notification(
        db=db,
        user_ids=recipients,
        notification_type=NotificationType.PROJECT_COMPLETED,
        title=title,
        message=message,
        data={
            "project_id": project_id,
            "project_title": project_title,
            "organization_id": organization_id,
        },
    )


# Note: The duplicate notify_project_deleted and notify_project_archived functions below were
# kept during migration from task-based to project-based system. Using the ones defined above.


def notify_project_deleted(
    db: Session,
    project_id: str,
    project_title: str,
    deleted_by_user_id: str,
    deleted_by_username: str,
    organization_id: str,
):
    """Notify organization members when a project is deleted"""
    recipients = NotificationService.get_notification_recipients(
        db=db,
        event_type=NotificationType.PROJECT_DELETED,
        context={"organization_id": organization_id, "project_id": project_id},
    )

    # Don't notify the user who deleted the project
    recipients = [r for r in recipients if r != deleted_by_user_id]

    if not recipients:
        return

    title = f"Project Deleted: {project_title}"
    message = f"{deleted_by_username} has deleted project '{project_title}'"

    NotificationService.create_notification(
        db=db,
        user_ids=recipients,
        notification_type=NotificationType.PROJECT_DELETED,
        title=title,
        message=message,
        data={
            "project_id": project_id,
            "project_title": project_title,
            "deleted_by_user_id": deleted_by_user_id,
            "deleted_by_username": deleted_by_username,
            "organization_id": organization_id,
            "timestamp": datetime.utcnow().isoformat(),
        },
    )


def notify_project_archived(
    db: Session,
    project_id: str,
    project_title: str,
    archived_by_user_id: str,
    archived_by_username: str,
    organization_id: str,
):
    """Notify organization members when a project is archived"""
    recipients = NotificationService.get_notification_recipients(
        db=db,
        event_type=NotificationType.PROJECT_ARCHIVED,
        context={"organization_id": organization_id, "project_id": project_id},
    )

    # Don't notify the user who archived the project
    recipients = [r for r in recipients if r != archived_by_user_id]

    if not recipients:
        return

    title = f"Project Archived: {project_title}"
    message = f"{archived_by_username} has archived project '{project_title}'"

    NotificationService.create_notification(
        db=db,
        user_ids=recipients,
        notification_type=NotificationType.PROJECT_ARCHIVED,
        title=title,
        message=message,
        data={
            "project_id": project_id,
            "project_title": project_title,
            "archived_by_user_id": archived_by_user_id,
            "archived_by_username": archived_by_username,
            "organization_id": organization_id,
            "timestamp": datetime.utcnow().isoformat(),
        },
    )


def notify_data_import_success(
    db: Session,
    project_id: str,
    project_title: str,
    imported_by_user_id: str,
    imported_by_username: str,
    organization_id: str,
    imported_items_count: int,
):
    """Notify organization members when data is successfully imported into a project"""
    recipients = NotificationService.get_notification_recipients(
        db=db,
        event_type=NotificationType.DATA_IMPORT_SUCCESS,
        context={"organization_id": organization_id, "project_id": project_id},
    )

    if not recipients:
        return

    title = f"Data Import Completed: {project_title}"
    message = f"{imported_by_username} has imported {imported_items_count} items into project '{project_title}'"

    NotificationService.create_notification(
        db=db,
        user_ids=recipients,
        notification_type=NotificationType.DATA_IMPORT_SUCCESS,
        title=title,
        message=message,
        data={
            "project_id": project_id,
            "project_title": project_title,
            "imported_by_user_id": imported_by_user_id,
            "imported_by_username": imported_by_username,
            "imported_items_count": imported_items_count,
            "organization_id": organization_id,
            "timestamp": datetime.utcnow().isoformat(),
        },
    )


def notify_labeling_config_updated(
    db: Session,
    project_id: str,
    project_title: str,
    updated_by_user_id: str,
    updated_by_username: str,
    organization_id: str,
):
    """Notify project members when labeling configuration is updated"""
    recipients = NotificationService.get_notification_recipients(
        db=db,
        event_type=NotificationType.LABELING_CONFIG_UPDATED,
        context={"organization_id": organization_id, "project_id": project_id},
    )

    # Don't notify the user who updated the config
    recipients = [r for r in recipients if r != updated_by_user_id]

    if not recipients:
        return

    title = f"Labeling Config Updated: {project_title}"
    message = f"{updated_by_username} has updated the labeling configuration for project '{project_title}'"

    NotificationService.create_notification(
        db=db,
        user_ids=recipients,
        notification_type=NotificationType.LABELING_CONFIG_UPDATED,
        title=title,
        message=message,
        data={
            "project_id": project_id,
            "project_title": project_title,
            "updated_by_user_id": updated_by_user_id,
            "updated_by_username": updated_by_username,
            "organization_id": organization_id,
            "timestamp": datetime.utcnow().isoformat(),
        },
    )
