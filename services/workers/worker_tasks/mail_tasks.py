"""Mail Celery tasks: invitations, account activation and link confirmation mails, and the notification batch.

Split out of ``services/workers/tasks.py``; behaviour unchanged. The task names, queues
and decorator arguments are the original ones. Names that live in ``tasks`` (the database
session, the logger, helpers other modules also call) are read through the ``tasks`` module
at call time, so patching ``tasks.<name>`` keeps working.
"""

from typing import Any, Dict, List, Optional

from sqlalchemy.exc import DBAPIError, OperationalError

import tasks
from session_transactions import end_transaction
from worker_celery import app


# digest.process_all_digests and digest.send_test_digest tasks were
# removed here — the underlying email-digest feature was deleted at the
# User model level (see models.py around line 223), so both tasks could
# only ever AttributeError at runtime. The matching beat schedule entry,
# the digest_service.py module, and the celery-beat scheduler container
# in docker-compose are all gone too. Reviving needs the User columns
# (enable_email_digest, digest_frequency, digest_time, digest_days,
# last_digest_sent) plus a digest.html email template (also missing).


# Email tasks for invitation system

# Seconds between the queued mails of one bulk invite, see
# send_bulk_invitations_task.
INVITATION_FANOUT_SPACING_SECONDS = 0.5

# Mail tasks ack LATE (the message stays on the queue until the task returns)
# and are requeued when their worker dies. The default early ack drops an
# in-flight mail silently: the 2026-09-17 OOM kill of the mail pod could have
# swallowed an invitation with no retry and no error anywhere. Redelivery can
# send one mail twice, which is harmless here (the invitation link is the same
# token) and far better than an invitation that never arrives. The heavy
# evaluation tasks already run this way.
_MAIL_DELIVERY_GUARANTEES = {"acks_late": True, "reject_on_worker_lost": True}


# Keeps a pathological provider message from bloating the row. The prefix is
# what an admin needs; the tail never carries the useful part.
INVITATION_ERROR_MAX_CHARS = 500


def _record_invitation_email(
    invitation_id: str,
    *,
    attempt: bool = False,
    sent: bool = False,
    error: Optional[str] = None,
) -> None:
    """Write the invitation-mail delivery state onto the invitation row.

    The mail worker used to leave no durable trace of a send: the log line
    scrolled away and the Celery result expired after a day, so an OOM-killed
    worker looked exactly like a delivered invitation. This stamps the
    outcome on ``invitations`` so the admin UI can show it and the resend
    endpoint has something to gate on.

    Never raises. Bookkeeping is strictly secondary to the mail: an exception
    here would be caught by the task's ``autoretry_for=(Exception,)`` and
    resend a message the mail provider already accepted.

    Args:
        invitation_id: row to stamp.
        attempt: this call starts a send attempt (bumps the counter and the
            last-attempt clock).
        sent: the mail provider accepted the message (stamps ``email_sent_at`` and
            clears the last error).
        error: failure reason to store. Ignored when ``sent`` is true.
    """
    if not tasks.HAS_DATABASE or not invitation_id:
        return

    from datetime import datetime, timezone

    db = None
    try:
        from models import Invitation

        db = tasks.SessionLocal()
        invitation = (
            db.query(Invitation).filter(Invitation.id == invitation_id).first()
        )
        if invitation is None:
            # Cancelled mid-flight, or a synthetic id from a probe send.
            tasks.logger.warning(
                f"Invitation {invitation_id} not found; skipping mail bookkeeping"
            )
            return

        now = datetime.now(timezone.utc)
        if attempt:
            invitation.email_attempts = (invitation.email_attempts or 0) + 1
            invitation.email_last_attempt_at = now
        if sent:
            invitation.email_sent_at = now
            invitation.email_last_error = None
        elif error is not None:
            invitation.email_last_error = error[:INVITATION_ERROR_MAX_CHARS]
        db.commit()
    except Exception as e:
        tasks.logger.error(
            f"Failed to record invitation mail state for {invitation_id}: {e}"
        )
        if db is not None:
            try:
                db.rollback()
            except Exception:
                pass
    finally:
        if db is not None:
            try:
                db.close()
            except Exception:
                pass


@app.task(
    name="emails.send_invitation",
    bind=True,
    autoretry_for=(Exception,),
    retry_kwargs={'max_retries': 3, 'countdown': 60},
    **_MAIL_DELIVERY_GUARANTEES,
)
def send_invitation_email_task(
    self,
    invitation_id: str,
    to_email: str,
    inviter_name: str,
    organization_name: str,
    invitation_url: str,
    role: str,
    host: str = None,
) -> Dict[str, Any]:
    """
    Send organization invitation email via Celery

    Args:
        invitation_id: ID of the invitation record
        to_email: Recipient email
        inviter_name: Name of person sending invitation
        organization_name: Organization name
        invitation_url: URL to accept invitation
        role: Role being offered

    Returns:
        Dictionary with send status. The full address is neither logged nor
        returned: the Celery result is logged on success.
    """
    from account_activation import mask_email

    recipient_hint = mask_email(to_email)
    tasks.logger.info(f"Sending invitation email for invitation {invitation_id} ({organization_name})")

    # Stamp the attempt before the send. A worker killed mid-send then still
    # leaves a visible "attempted, never confirmed" state behind.
    _record_invitation_email(invitation_id, attempt=True)

    try:
        from email_service import email_service
        from mailer.mail_client import build_mail_client
        from sendgrid_client import SendGridClient

        client = build_mail_client(SendGridClient)

        from mailer.branding import resolve_email_brand

        brand = resolve_email_brand(host)

        subject, html_body = email_service.build_invitation_email(
            organization_name=organization_name,
            inviter_name=inviter_name,
            role=role,
            invitation_url=invitation_url,
            brand_name=brand.name,
            brand_tagline=brand.tagline,
            language=brand.default_language,
        )

        result = client.send_message(
            to=[to_email],
            subject=subject,
            html_body=html_body,
            from_address=brand.from_address,
            from_name=brand.from_name,
            disable_tracking=True,
            essential=True,
        )

        if result.get("status") == "success":
            tasks.logger.info(f"Invitation email sent successfully for invitation {invitation_id}")
            _record_invitation_email(invitation_id, sent=True)
            return {
                "status": "success",
                "invitation_id": invitation_id,
                "recipient_hint": recipient_hint,
                "organization": organization_name,
                "message_id": result.get("message_id", "unknown"),
            }

        # Differentiate retryable vs permanent mail provider failures. Without
        # this every 400 (malformed recipient), 401 (bad API key), 403
        # (suspended account), etc. burned three full 60s-spaced retries
        # via autoretry_for=(Exception,) + max_retries=3, occupying the
        # rate-limited (30/m) emails queue. 429 stays retryable — that's
        # the provider asking us to back off.
        status_code = result.get("status_code")
        error_msg = result.get("error", "Unknown mail provider error")
        if status_code is not None and 400 <= status_code < 500 and status_code != 429:
            tasks.logger.error(
                f"Permanent mail provider {status_code} for invitation {invitation_id}; "
                f"not retrying: {error_msg}"
            )
            _record_invitation_email(
                invitation_id, error=f"Mail provider {status_code}: {error_msg}"
            )
            return {
                "status": "failed_permanent",
                "invitation_id": invitation_id,
                "recipient_hint": recipient_hint,
                "status_code": status_code,
                "error": error_msg,
            }

        tasks.logger.error(
            f"Retryable mail provider failure for invitation {invitation_id} "
            f"(status_code={status_code}): {error_msg}"
        )
        _record_invitation_email(
            invitation_id, error=f"Mail provider {status_code}: {error_msg} (retrying)"
        )
        raise RuntimeError(f"Mail provider error: {error_msg}")

    except RuntimeError:
        # Already classified as retryable above — the error is recorded there.
        raise
    except Exception as e:
        tasks.logger.error(f"Error sending invitation email for invitation {invitation_id}: {str(e)}")
        _record_invitation_email(
            invitation_id, error=f"{type(e).__name__}: {e} (retrying)"
        )
        raise


@app.task(
    name="emails.send_account_activation",
    bind=True,
    autoretry_for=(Exception,),
    retry_kwargs={'max_retries': 3, 'countdown': 60},
    **_MAIL_DELIVERY_GUARANTEES,
)
def send_account_activation_task(
    self,
    user_id: str,
    host: str = None,
    target_email: str = None,
    force: bool = False,
) -> Dict[str, Any]:
    """Send the "Konto aktivieren" mail to a passwordless (LTI) account.

    Single writer for activation-token minting — both the auto path (first
    LTI provisioning) and the fallback path (sub-only account entered an
    address) enqueue this task. The eligibility guard makes double-fires
    no-ops and refuses activated accounts; the token is committed BEFORE the
    send so a delivered link always exists in the DB. ``target_email`` (the
    fallback path) parks in ``pending_activation_email`` and is adopted only
    when the link is clicked. The full address is neither logged nor returned:
    the Celery result is logged on success.
    """
    from sqlalchemy import func as sa_func
    from sqlalchemy import select as sa_select

    from account_activation import (
        ACTIVATION_TOKEN_EXPIRY,
        activation_eligibility,
        build_activation_link,
        current_or_new_activation_token,
        mail_language_for,
        mask_email,
    )
    from email_service import email_service
    from mailer.branding import resolve_email_brand
    from mailer.mail_client import build_mail_client
    from models import User as DBUser
    from sendgrid_client import SendGridClient

    # Addresses are stored lowercased (as signup and LMS provisioning do), so
    # reset and login, which match exactly, find the account again.
    target_email = target_email.strip().lower() if target_email else target_email
    db = tasks.SessionLocal()
    try:
        user = db.execute(
            sa_select(DBUser).where(DBUser.id == user_id).with_for_update()
        ).scalar_one_or_none()
        if user is None:
            tasks.logger.warning(f"Activation mail: user {user_id} not found; skipping")
            return {"status": "skipped", "reason": "user_not_found"}

        skip = activation_eligibility(user, target_email=target_email)
        if skip is not None:
            tasks.logger.info(f"Activation mail for {user_id} skipped: {skip}")
            return {"status": "skipped", "reason": skip}

        if target_email:
            taken = db.execute(
                sa_select(DBUser.id).where(
                    sa_func.lower(DBUser.email) == target_email,
                    DBUser.id != user.id,
                )
            ).first()
            if taken is not None:
                tasks.logger.warning(
                    f"Activation mail for {user_id}: target email taken; aborting"
                )
                return {"status": "skipped", "reason": "email_taken"}

        token = current_or_new_activation_token(
            user, pending_email=target_email, force=force
        )
        recipient = target_email or user.email
        recipient_hint = mask_email(recipient)
        # The user's language, German by default (not the host brand's).
        language = mail_language_for(user)
        # Commit before sending: a link that reaches a mailbox must resolve.
        db.commit()

        brand = resolve_email_brand(host)
        subject, html_body = email_service.build_account_activation_email(
            activation_url=build_activation_link(brand, token),
            brand_name=brand.name,
            frontend_host=brand.frontend_url.split("://", 1)[-1],
            language=language,
            expiry_days=ACTIVATION_TOKEN_EXPIRY.days,
        )

        result = build_mail_client(SendGridClient).send_message(
            to=[recipient],
            subject=subject,
            html_body=html_body,
            from_address=brand.from_address,
            from_name=brand.from_name,
            disable_tracking=True,
            essential=True,
        )

        if result.get("status") == "success":
            tasks.logger.info(f"Activation email sent to {recipient_hint} (user {user_id})")
            return {
                "status": "success",
                "user_id": user_id,
                "recipient_hint": recipient_hint,
                "message_id": result.get("message_id", "unknown"),
            }

        # Same permanent-vs-retryable split as the invitation task: 4xx
        # (except 429) must not burn three retries on the rate-limited queue.
        status_code = result.get("status_code")
        error_msg = result.get("error", "Unknown mail provider error")
        if status_code is not None and 400 <= status_code < 500 and status_code != 429:
            tasks.logger.error(
                f"Permanent mail provider {status_code} for activation mail to "
                f"{recipient_hint} (user {user_id}); not retrying: {error_msg}"
            )
            return {
                "status": "failed_permanent",
                "user_id": user_id,
                "recipient_hint": recipient_hint,
                "status_code": status_code,
                "error": error_msg,
            }

        tasks.logger.error(
            f"Retryable mail provider failure for activation mail to {recipient_hint} "
            f"(user {user_id}, status_code={status_code}): {error_msg}"
        )
        raise RuntimeError(f"Mail provider error: {error_msg}")
    except RuntimeError:
        raise
    except Exception as e:
        tasks.logger.error(f"Error sending activation email for user {user_id}: {str(e)}")
        raise
    finally:
        db.close()


@app.task(
    name="emails.send_account_link_confirmation",
    bind=True,
    autoretry_for=(Exception,),
    retry_kwargs={'max_retries': 3, 'countdown': 60},
    **_MAIL_DELIVERY_GUARANTEES,
)
def send_account_link_confirmation_task(
    self,
    user_id: str,
    token: str,
    host: str = None,
    connection_name: str = None,
    organization_name: str = None,
) -> Dict[str, Any]:
    """Mail the link that confirms linking an LMS sign-in to an account.

    The extended overlay queues this when someone who started an LMS
    activity chooses the email proof for the existing account at the LMS
    address (owner decision D6). It mints and stores ``token`` itself; this
    task only delivers the link to the account's own address.

    ``host`` is the connection's brand host (never a browser header); it
    picks sender, link host and brand name. The mail goes out in the user's
    language, German by default. ``account_link_mail_eligibility`` is checked
    again here, so an account that became ineligible after the request (for
    example a superadmin, or an address that is no longer proven) gets no
    mail. Neither the token nor the full address is logged or returned: the
    Celery result is logged on success.
    """
    from sqlalchemy import select as sa_select

    from account_activation import (
        ACCOUNT_LINK_TOKEN_EXPIRY,
        account_link_mail_eligibility,
        build_account_link_url,
        clean_display_name,
        mail_language_for,
        mask_email,
    )
    from email_service import email_service
    from mailer.branding import resolve_email_brand
    from mailer.mail_client import build_mail_client
    from models import User as DBUser
    from sendgrid_client import SendGridClient

    if not token:
        tasks.logger.warning(f"Account link mail for {user_id} skipped: missing token")
        return {"status": "skipped", "reason": "missing_token"}

    db = tasks.SessionLocal()
    try:
        user = db.execute(
            sa_select(DBUser).where(DBUser.id == user_id)
        ).scalar_one_or_none()
        skip = account_link_mail_eligibility(user)
        if skip is not None:
            tasks.logger.info(f"Account link mail for {user_id} skipped: {skip}")
            return {"status": "skipped", "reason": skip}
        recipient = user.email
        language = mail_language_for(user)
    finally:
        # Nothing is written: release the connection before the network call.
        db.close()

    recipient_hint = mask_email(recipient)
    try:
        brand = resolve_email_brand(host)
        subject, html_body = email_service.build_account_link_confirmation_email(
            confirm_url=build_account_link_url(brand.frontend_url, token),
            connection_name=clean_display_name(connection_name),
            organization_name=clean_display_name(organization_name),
            brand_name=brand.name,
            frontend_host=brand.frontend_url.split("://", 1)[-1],
            language=language,
            expiry_hours=int(ACCOUNT_LINK_TOKEN_EXPIRY.total_seconds() // 3600),
        )

        result = build_mail_client(SendGridClient).send_message(
            to=[recipient],
            subject=subject,
            html_body=html_body,
            from_address=brand.from_address,
            from_name=brand.from_name,
            disable_tracking=True,
            essential=True,
        )
    except Exception as e:
        tasks.logger.error(
            f"Error sending account link mail for user {user_id}: "
            f"{type(e).__name__}"
        )
        raise

    if result.get("status") == "success":
        tasks.logger.info(f"Account link mail sent to {recipient_hint} (user {user_id})")
        return {
            "status": "success",
            "user_id": user_id,
            "recipient_hint": recipient_hint,
            "message_id": result.get("message_id", "unknown"),
        }

    # Same permanent-vs-retryable split as the activation task: 4xx (except
    # 429) must not burn three retries on the rate-limited queue.
    status_code = result.get("status_code")
    error_msg = result.get("error", "Unknown mail provider error")
    if status_code is not None and 400 <= status_code < 500 and status_code != 429:
        tasks.logger.error(
            f"Permanent mail provider {status_code} for account link mail to "
            f"{recipient_hint} (user {user_id}); not retrying: {error_msg}"
        )
        return {
            "status": "failed_permanent",
            "user_id": user_id,
            "recipient_hint": recipient_hint,
            "status_code": status_code,
            "error": error_msg,
        }

    tasks.logger.error(
        f"Retryable mail provider failure for account link mail to {recipient_hint} "
        f"(user {user_id}, status_code={status_code}): {error_msg}"
    )
    raise RuntimeError(f"Mail provider error: {error_msg}")


@app.task(name="emails.send_bulk_invitations", **_MAIL_DELIVERY_GUARANTEES)
def send_bulk_invitations_task(invitations_data: List[Dict]) -> Dict[str, Any]:
    """
    Send multiple invitation emails with rate limiting

    Args:
        invitations_data: List of invitation dictionaries with email details

    Returns:
        Dictionary with bulk send statistics
    """
    tasks.logger.info(f"📨 Processing bulk invitations: {len(invitations_data)} recipients")

    sent = 0
    failed = 0
    results = []

    for idx, invitation in enumerate(invitations_data):
        try:
            # Queue individual invitation with progressive delay to avoid overwhelming mail server
            result = send_invitation_email_task.apply_async(
                args=[
                    invitation.get('invitation_id'),
                    invitation.get('to_email'),
                    invitation.get('inviter_name'),
                    invitation.get('organization_name'),
                    invitation.get('invitation_url'),
                    invitation.get('role'),
                ],
                kwargs={'host': invitation.get('host')},
                # Spread the batch so a course launch does not arrive as one
                # spike. 0.5 s matches the 120/m rate limit in
                # celery_queues.task_annotations, so neither brake idles the
                # other: 300 invitations go out in ~2.5 min. It was 2 s, which
                # pinned a 300-address launch to 10 min no matter what the rate
                # limit allowed.
                countdown=idx * INVITATION_FANOUT_SPACING_SECONDS,
            )
            sent += 1
            results.append(
                {
                    "invitation_id": invitation.get('invitation_id'),
                    "task_id": result.id,
                    "status": "queued",
                }
            )
            tasks.logger.info(
                f"📮 Queued invitation {sent}/{len(invitations_data)} "
                f"for invitation {invitation.get('invitation_id')}"
            )

        except Exception as e:
            tasks.logger.error(
                f"❌ Failed to queue invitation {invitation.get('invitation_id')}: {e}"
            )
            failed += 1
            results.append(
                {
                    "invitation_id": invitation.get('invitation_id'),
                    "status": "failed",
                    "error": str(e),
                }
            )

    tasks.logger.info(f"✅ Bulk invitation processing complete: {sent} queued, {failed} failed")

    return {"sent": sent, "failed": failed, "total": len(invitations_data), "results": results}


def _resolve_notification_brand_host(db, user, notification_type, data) -> Optional[str]:
    """Extension hook: the host whose brand a notification email carries.

    The extended edition knows which recipients use the student product and
    returns its host for them, so the email comes from that brand and links
    there. Community edition, or no opinion: None, which resolves to the
    BenGER brand. Never raises: a failing hook must not drop the email.
    """
    import extension_registry

    for package, getter in extension_registry.worker_attrs(
        "get_notification_brand_host_fn"
    ):
        try:
            brand_host_fn = getter()
            if brand_host_fn is None:
                continue
            host = brand_host_fn(db, user, notification_type, data)
        except Exception as hook_err:  # defensive: branding must not drop the email
            tasks.logger.error(
                f"notification brand hook of {package} failed for user "
                f"{getattr(user, 'id', None)}: {hook_err}"
            )
            try:
                db.rollback()
            except Exception:
                pass
            continue
        if host is not None:
            return host
    return None


@app.task(
    name="emails.send_notification_batch",
    autoretry_for=(OperationalError, DBAPIError),
    retry_kwargs={"max_retries": 3, "countdown": 60},
    **_MAIL_DELIVERY_GUARANTEES,
)
def send_notification_batch_task(notification_data: List[Dict]) -> Dict[str, Any]:
    """Send a batch of in-app-notification emails.

    Replaces the prior pattern in `notification_service.create_notification`
    where `asyncio.create_task(_send_email_notifications(db, ...))` ran the
    sync `requests.post` SendGrid call on the API event loop and reused the
    request-scoped DB session in a fire-and-forget task. Both were
    catastrophic under fan-out (notify_project_created → every org member +
    every superadmin); see 2026-05-18 postmortem.

    Owns its own DB session. Per-recipient SendGrid failures (4xx/5xx) are
    swallowed and counted as `failed` so one bad address doesn't tank the
    whole batch. Task-level retry is narrowed to transient DB errors
    (OperationalError / DBAPIError) — previously `autoretry_for=(Exception,)`
    would burn 3 retries × 60s on any non-DB outer failure
    (ImportError, SendGrid client init crash, …) that no amount of
    retrying would ever fix.
    """
    if not notification_data:
        return {"sent": 0, "failed": 0, "skipped": 0}

    sent = failed = skipped = 0
    db = tasks.SessionLocal()
    try:
        from email_service import email_service
        from mailer.branding import is_student_locked_host, resolve_email_brand
        from mailer.notification_links import (
            evaluation_received_path,
            is_submission_notice_type,
        )
        from models import Notification, User
        try:
            from email_validation import is_valid_email
        except ImportError:
            def is_valid_email(e: str) -> bool:
                return "@" in (e or "") and "." in (e or "")

        for notif_dict in notification_data:
            try:
                user = db.query(User).filter(User.id == notif_dict["user_id"]).first()
                if not user or not user.email:
                    skipped += 1
                    continue

                if not is_valid_email(user.email):
                    tasks.logger.warning(f"Skipping notification for user {user.id} - invalid email")
                    skipped += 1
                    continue

                if tasks.HAS_NOTIFICATION_SERVICE and not tasks.NotificationService._user_wants_channel(
                    db, user.id, notif_dict["type"], "email"
                ):
                    skipped += 1
                    continue

                # A grading or returned-submission email links to a page
                # behind login. An account without a password (LTI-provisioned,
                # or never activated) cannot sign in there directly, so it only
                # gets the in-app notification.
                if is_submission_notice_type(notif_dict["type"]) and not getattr(
                    user, "hashed_password", None
                ):
                    skipped += 1
                    continue

                # Hydrate a minimal Notification ORM object — only the
                # attributes the template path reads. We pass an unattached
                # instance, never add it to the session.
                notif = Notification(
                    id=notif_dict.get("id"),
                    user_id=notif_dict["user_id"],
                    type=notif_dict["type"],
                    title=notif_dict.get("title", ""),
                    message=notif_dict.get("message", ""),
                    data=notif_dict.get("data") or {},
                )

                # Brand (From identity, link host) per recipient. Grading
                # notifications also get a link to the page that shows the
                # grading: the student exam page on the student surface,
                # My Tasks otherwise.
                notif_data = notif_dict.get("data") or {}
                brand_host = tasks._resolve_notification_brand_host(
                    db, user, notif_dict["type"], notif_data
                )
                brand = resolve_email_brand(brand_host)
                email_context = {"user_name": getattr(user, "name", None)}
                if is_submission_notice_type(notif_dict["type"]):
                    student_surface = is_student_locked_host(brand_host) or (
                        getattr(user, "preferred_ui_mode", None) == "student"
                    )
                    path = evaluation_received_path(notif_data, student_surface)
                    if path:
                        email_context["action_url"] = brand.frontend_url.rstrip("/") + path

                # This recipient's reads are done: the mail provider's call
                # (up to its HTTP timeout, per recipient) runs with no
                # transaction open (session_transactions).
                end_transaction(db)

                # `send_notification_email` is `async` but the underlying
                # SendGrid call is sync. Run via asyncio.run on the worker
                # process — Celery doesn't have an event loop by default.
                import asyncio as _aio
                ok = _aio.run(
                    email_service.send_notification_email(
                        user_email=user.email,
                        notification=notif,
                        context=email_context,
                        brand=brand,
                    )
                )
                if ok:
                    sent += 1
                else:
                    failed += 1
            except Exception as e:
                tasks.logger.error(
                    f"Notification email failed for {notif_dict.get('user_id')}: {e}"
                )
                failed += 1
                # A failed read must not leave the session unusable for the
                # next recipient.
                db.rollback()
    finally:
        db.close()

    tasks.logger.info(
        f"📬 send_notification_batch: {sent} sent, {failed} failed, {skipped} skipped"
    )
    return {"sent": sent, "failed": failed, "skipped": skipped, "total": len(notification_data)}
