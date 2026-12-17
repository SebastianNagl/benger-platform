"""Auth: email verification handlers."""
import asyncio

from account_activation import mask_email
from sqlalchemy import func

from services import auth_rate_limit

from ._common import *  # noqa: F401,F403  (binds _common.__all__ — the shared surface)

@router.post("/verify-email")
def verify_email(
    verification_request: EmailVerificationRequest,
    db: Session = Depends(get_db),
):
    """Verify email address using verification token (POST with body)"""
    success, message = email_verification_service.verify_email_with_token(
        db=db, token=verification_request.token
    )

    if success:
        logger.info(f"Email verification successful: {message}")
        return {"success": True, "message": message}
    else:
        logger.warning(f"Email verification failed: {message}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=message,
        )


@router.post("/verify-email/{token}")
def verify_email_with_token(token: str, db: Session = Depends(get_db)):
    """Verify email address using verification token (path parameter)"""
    try:
        success, message = email_verification_service.verify_email_with_token(db, token)

        if success:
            return {"success": True, "message": message}
        else:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=message)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error verifying email with token: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to verify email",
        )


@router.post("/resend-verification")
async def resend_verification_email(
    resend_request: ResendVerificationRequest,
    request: Request = None,
    db: Session = Depends(get_db),
):
    """Resend email verification link.

    Limited to 60 requests per hour per client IP by default
    (``AUTH_IP_LIMIT_VERIFY_MAIL``) and 3 per hour per
    submitted address (429 ``rate_limited``), counted whether or not the
    address exists.
    """
    from models import User as DBUser

    # This handler stays async (it awaits the mail coroutine): the blocking
    # limiter calls run in a worker thread.
    await asyncio.to_thread(
        auth_rate_limit.enforce_ip_limit, request, auth_rate_limit.VERIFICATION_MAIL
    )
    await asyncio.to_thread(
        auth_rate_limit.enforce_account_limit,
        request,
        resend_request.email,
        auth_rate_limit.VERIFICATION_MAIL,
        auth_rate_limit.MAIL_ACCOUNT_LIMIT,
    )

    user = (
        db.query(DBUser)
        .filter(func.lower(DBUser.email) == resend_request.email.strip().lower())
        .first()
    )

    # Always return success to prevent email enumeration
    if not user:
        logger.info(
            "Verification resend requested for non-existent email: "
            f"{mask_email(resend_request.email)}"
        )
        return {
            "message": "If the email exists and is unverified, a verification link has been sent"
        }

    if user.email_verified:
        logger.info(f"Verification resend requested for already verified user: {user.id}")
        return {
            "message": "If the email exists and is unverified, a verification link has been sent"
        }

    try:
        resend_host = (
            (request.headers.get("x-forwarded-host") or request.headers.get("host"))
            if request
            else None
        )
        success = await email_verification_service.send_verification_email(
            db=db, user=user, language=resend_request.language, host=resend_host
        )
        if success:
            logger.info(f"Verification email resent to user: {user.id}")
        else:
            logger.warning(f"Failed to resend verification email to user: {user.id}")
    except Exception as e:
        logger.error(f"Error resending verification email: {e}")

    return {"message": "If the email exists and is unverified, a verification link has been sent"}


@router.post("/verify-email-enhanced/{token}", response_model=EmailVerificationEnhancedResponse)
def verify_email_enhanced(
    token: str,
    db: Session = Depends(get_db),
):
    """Enhanced email verification that returns user type info"""
    from models import Invitation
    from models import User as DBUser

    # Invite link sign-ups complete inside the confirmation; whatever they
    # joined from here on is reported back, so the page can say so.
    confirmation_started = datetime.now(timezone.utc)
    success, message = email_verification_service.verify_email_with_token(db, token)

    if not success:
        return EmailVerificationEnhancedResponse(
            success=False,
            message=message,
            user_type="unknown",
            profile_completed=False,
            redirect_url=None,
        )

    # Get user from token to determine type
    from auth_module.email_verification import email_verification_service as evs

    token_data = evs.validate_verification_token(token)
    if not token_data:
        return EmailVerificationEnhancedResponse(
            success=True,
            message=message,
            user_type="unknown",
            profile_completed=True,
            redirect_url="/login",
        )

    user_id, email = token_data
    db_user = db.query(DBUser).filter(DBUser.id == user_id).first()

    if not db_user:
        return EmailVerificationEnhancedResponse(
            success=True,
            message=message,
            user_type="unknown",
            profile_completed=True,
            redirect_url="/login",
        )

    user_type = "invited" if db_user.created_via_invitation else "self_registered"

    # Check for pending invitations
    invitation_info = None
    if db_user.created_via_invitation and db_user.invitation_token:
        invitation = (
            db.query(Invitation).filter(Invitation.token == db_user.invitation_token).first()
        )
        if invitation:
            invitation_info = {
                "organization_id": invitation.organization_id,
                "role": invitation.role.value,
            }

    # Determine redirect URL
    if db_user.created_via_invitation and not db_user.profile_completed:
        redirect_url = "/complete-profile"
    elif db_user.created_via_invitation:
        redirect_url = (
            f"/organizations/{invitation_info['organization_id']}"
            if invitation_info
            else "/dashboard"
        )
    else:
        redirect_url = "/login"

    from services.invite_link_service import joined_since

    try:
        invite_link_joins = joined_since(db, db_user.id, confirmation_started)
    except Exception as e:  # noqa: BLE001 - the confirmation itself succeeded
        logger.error(f"Could not list invite link joins of user {db_user.id}: {e}")
        invite_link_joins = []

    return EmailVerificationEnhancedResponse(
        success=True,
        message=message,
        user_type=user_type,
        profile_completed=db_user.profile_completed,
        redirect_url=redirect_url,
        invitation_info=invitation_info,
        invite_link_joins=invite_link_joins,
    )
