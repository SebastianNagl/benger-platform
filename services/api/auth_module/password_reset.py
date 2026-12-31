"""
Password reset service for handling password reset requests and token validation
"""

import asyncio
import secrets
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import and_
from sqlalchemy.orm import Session

from account_activation import verify_email_by_link
from auth_module.user_service import get_password_hash
from database import keep_loaded_on_commit
from models import User


class PasswordResetService:
    """Service for handling password reset functionality"""

    TOKEN_EXPIRY_HOURS = 24  # Password reset tokens expire after 24 hours

    def __init__(self):
        pass

    def generate_reset_token(self) -> str:
        """Generate a secure random reset token"""
        return secrets.token_urlsafe(32)

    def create_password_reset_token(self, db: Session, user: User) -> str:
        """
        Create a password reset token for a user

        Args:
            db: Database session
            user: User requesting password reset

        Returns:
            Reset token string
        """
        token = self.generate_reset_token()
        expiry = datetime.now(timezone.utc) + timedelta(hours=self.TOKEN_EXPIRY_HOURS)

        # Store token in user record (you may want to create a separate table for this)
        user.password_reset_token = token
        user.password_reset_expires = expiry
        # The reset link goes to user.email and replaces any activation link
        # mailed to a parked address. Leaving that address parked would make
        # the reset skip the email verification (the link seemingly went
        # elsewhere) and lock the account out of login.
        user.pending_activation_email = None
        db.commit()

        return token

    def validate_reset_token(self, db: Session, token: str) -> Optional[User]:
        """
        Validate a password reset token and return the associated user

        Args:
            db: Database session
            token: Reset token to validate

        Returns:
            User if token is valid, None otherwise
        """
        user = (
            db.query(User)
            .filter(
                and_(
                    User.password_reset_token == token,
                    User.password_reset_expires > datetime.now(timezone.utc),
                )
            )
            .first()
        )

        return user

    def reset_password(self, db: Session, token: str, new_password: str) -> bool:
        """
        Reset a user's password using a valid reset token

        Args:
            db: Database session
            token: Reset token
            new_password: New password to set

        Returns:
            True if password was reset successfully, False otherwise
        """
        user = self.validate_reset_token(db, token)
        if not user:
            return False
        from auth_module.service import forbid_service_account

        forbid_service_account(user)

        # Update password. password_set also covers the first-password case:
        # a passwordless LTI account recovering via "Passwort vergessen" is
        # activated by this path exactly like by /auth/activate-account.
        user.hashed_password = get_password_hash(new_password)
        user.password_set = True
        # The reset link was mailed to user.email, so using it proves the
        # mailbox. Without this an account whose address is still unproven
        # (e.g. supplied by an LMS) could set a password but never log in.
        newly_verified = verify_email_by_link(user, method="self")

        # Clear reset token
        user.password_reset_token = None
        user.password_reset_expires = None

        # A reset is how someone recovers an account they may have lost to
        # an attacker: end every session, or a stolen refresh cookie would
        # keep working for its full lifetime.
        from services.refresh_token_service import revoke_user_tokens

        revoke_user_tokens(db, str(user.id), commit=False)

        db.commit()

        # A self-signup that never got its verification mail can recover this
        # way; its address's open invitations count as accepted, as they
        # would on the verification link.
        if newly_verified:
            from auth_module.email_verification import email_verification_service

            email_verification_service.accept_pending_invitations(db, user)
        return True

    def clear_expired_tokens(self, db: Session) -> int:
        """
        Clear expired password reset tokens from the database

        Args:
            db: Database session

        Returns:
            Number of tokens cleared
        """
        expired_users = (
            db.query(User)
            .filter(
                and_(
                    User.password_reset_token.isnot(None),
                    User.password_reset_expires < datetime.now(timezone.utc),
                )
            )
            .all()
        )

        for user in expired_users:
            user.password_reset_token = None
            user.password_reset_expires = None

        db.commit()
        return len(expired_users)

    async def send_password_reset_email(
        self, db: Session, user: User, base_url: str, language: str = "en"
    ) -> bool:
        """
        Send password reset email to user

        Args:
            db: Database session
            user: User to send email to
            base_url: Base URL for the reset link. The caller resolves it
                host-aware (``resolve_email_brand``) so a Vertretbar student
                lands on vertretbar.net, not the BenGER host; the FRONTEND_URL
                env is only the fallback when no base_url is supplied.
            language: Language for email template

        Returns:
            True if email was sent successfully, False otherwise
        """
        import os

        from email_service import EmailService

        # ``db`` is a sync session: write the token in a worker thread,
        # keeping ``user`` loaded, so nothing is reloaded on the event loop
        # and no transaction stays open across the mail provider call.
        def _write_token() -> str:
            with keep_loaded_on_commit(db):
                return self.create_password_reset_token(db, user)

        token = await asyncio.to_thread(_write_token)

        frontend_url = base_url or os.getenv("FRONTEND_URL", "")
        reset_link = f"{frontend_url}/reset-password/{token}"

        from extensions import emit_ops_event

        email_service = EmailService()
        try:
            sent = await email_service.send_password_reset_email(
                to_email=user.email,
                user_name=user.name or user.username,
                reset_link=reset_link,
                language=language,
            )
        except Exception:
            emit_ops_event("mail_outcome", mail_type="password_reset", outcome="failed")
            raise
        emit_ops_event(
            "mail_outcome", mail_type="password_reset", outcome="sent" if sent else "failed"
        )
        return sent


# Create a singleton instance
password_reset_service = PasswordResetService()
