"""
Email Service for BenGER (canonical, shared).

All outbound mail goes through ``mail_client.build_mail_client``: the SendGrid
HTTP API, or Cloudflare Email Sending when ``EMAIL_PROVIDER=cloudflare``. Templates are loaded
from the canonical ``/shared/email_templates/email`` directory and rendered
via Jinja2.

This module is the single source of truth for ``EmailService``. It used to
live as two divergent copies — ``services/api/services/email/email_service.py``
and ``services/workers/email_service.py`` — which both now re-export from here.
The two former copies are reconciled here as a behavioral *superset*:

* ``mail_enabled`` is always True at construction. The api copy used to
  consult an ``API_MAIL_SERVICE`` feature-flag row to set it; that row never
  existed in production and was deleted with the platform flag system
  (core 2.27), so construction never touches the database. Tests and
  callers may still set ``mail_enabled = False`` on an instance.
* ``send_notification_email`` keeps the worker's enum-or-string
  ``notification.type`` handling — ``send_notification_batch_task`` hydrates
  an unattached ``Notification`` with ``type`` as a plain string from the
  JSON payload, and SQLAlchemy doesn't coerce it until commit.
* ``is_available()`` (api-only originally) is preserved.
"""

import asyncio
import html
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from jinja2 import Environment, FileSystemLoader

from account_activation import mask_email
from email_templates.template_map import template_for
from mailer.branding import EmailBrand, resolve_email_brand
from mailer.mail_client import build_mail_client
from models import Notification
from sendgrid_client import SendGridClient

logger = logging.getLogger(__name__)

# Languages that have a localized template variant (``<base>_<lang>.html``).
# English is the unsuffixed base file.
LOCALIZED_TEMPLATE_LANGUAGES = ("de", "fr")


def _de_datetime(value: Any) -> str:
    """An ISO 8601 date-time as German "dd.mm.yyyy, HH:MM" in its own wall time.

    Empty for a missing or unparseable value, so a template never shows the
    raw string.
    """
    try:
        return datetime.fromisoformat(str(value)).strftime("%d.%m.%Y, %H:%M")
    except ValueError:
        return ""


def _escape_name(name: Optional[str]) -> str:
    """HTML-escape a display name for a mail body.

    Names are stored already escaped by the signup / profile sanitiser
    (``sanitize_user_input``), so unescape first: escaping once more would
    show "D&#x27;Amico" in the mail. The final escape neutralises any markup.
    """
    return html.escape(html.unescape(name or ""))


def _localized_template(base: str, language: Optional[str], *, fallback: str) -> str:
    """File name of ``base`` in ``language``.

    ``en`` is the unsuffixed ``<base>.html``; ``de``/``fr`` use the suffixed
    variants. An unsupported or missing language falls back to ``fallback``
    (``"en"`` or ``"de"``, whatever the mail defaulted to before French).
    """
    code = (language or "").strip().lower()[:2]
    if code not in ("en", *LOCALIZED_TEMPLATE_LANGUAGES):
        code = fallback
    return f"{base}.html" if code == "en" else f"{base}_{code}.html"


class EmailService:
    """Service for sending emails via SendGrid."""

    def __init__(self):
        """Initialize the email service. Never touches the database."""
        self.from_email = os.getenv("EMAIL_FROM_ADDRESS", "noreply@what-a-benger.net")
        self.from_name = os.getenv("EMAIL_FROM_NAME", "BenGER Platform")

        self.mail_enabled = True

        # SendGrid, or Cloudflare with SendGrid for the other brands (EMAIL_PROVIDER).
        self.mail_client = build_mail_client(SendGridClient)

        # Initialize template environment
        self.template_env = self._init_template_environment()

    def _init_template_environment(self) -> Environment:
        """Initialize Jinja2 template environment for email templates"""
        # Templates live in services/shared (mounted at /shared in both
        # Docker images) so the API and the workers render from the same
        # source. Previously each service had its own copy and the worker's
        # was empty, so every notification email dispatched from a Celery
        # task failed silently at template lookup.
        #
        # Default is derived from THIS module's location instead of the
        # hardcoded ``/shared/...`` container path: in the images this file
        # IS /shared/mailer/email_service.py so the result is identical,
        # while host runs (pytest outside Docker) resolve to the checkout —
        # the old absolute default made every email test fall back to the
        # generic "BenGER Notification" subject on hosts without /shared.
        default_template_dir = (
            Path(__file__).resolve().parent.parent / "email_templates" / "email"
        )
        template_dir = Path(
            os.environ.get("EMAIL_TEMPLATE_DIR", str(default_template_dir))
        )

        if not template_dir.exists():
            logger.warning(f"Template directory not found: {template_dir}")
            try:
                template_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                logger.warning(
                    f"Cannot create template directory (read-only filesystem?): {template_dir}"
                )

        env = Environment(
            loader=FileSystemLoader(str(template_dir)),
            autoescape=True,
            trim_blocks=True,
            lstrip_blocks=True,
        )

        # Add custom filters if needed
        env.filters["format_date"] = lambda dt: dt.strftime("%B %d, %Y") if dt else ""
        env.filters["de_datetime"] = _de_datetime

        return env

    def _render_template(
        self, template_name: str, context: Dict[str, Any], *, strict: bool = False
    ) -> tuple[str, str]:
        """
        Render an email template

        Args:
            template_name: Name of the template file
            context: Context variables for the template
            strict: Raise on a render failure instead of returning the
                generic fallback. For mails whose only purpose is a link:
                the fallback body carries none, so sending it is useless.

        Returns:
            Tuple of (subject, html_body)
        """
        try:
            template = self.template_env.get_template(template_name)
            rendered = template.render(**context)

            # Extract subject from first line if present
            lines = rendered.split('\n', 1)
            if len(lines) > 1 and lines[0].startswith('Subject:'):
                subject = lines[0].replace('Subject:', '').strip()
                html_body = lines[1].strip()
            else:
                subject = "BenGER Notification"
                html_body = rendered

            return subject, html_body

        except Exception as e:
            logger.error(f"Failed to render template {template_name}: {str(e)}")
            if strict:
                raise
            # Return fallback content
            return (
                "BenGER Notification",
                f"<p>{context.get('message', 'Notification from BenGER')}</p>",
            )

    async def test_connection(self) -> bool:
        """
        Test connection to mail server

        Returns:
            True if connection is successful, False otherwise
        """
        try:
            return await self.mail_client.test_connection()
        except Exception as e:
            logger.error(f"Mail server connection test failed: {str(e)}")
            return False

    def is_available(self) -> bool:
        """
        Check if email service is available and configured

        Returns:
            True if email service is available and configured
        """
        # Check if mail is enabled and the provider is configured
        return self.mail_enabled and bool(self.mail_client.api_key)

    async def send_notification_email(
        self,
        user_email: str,
        notification: Notification,
        context: Optional[Dict[str, Any]] = None,
        brand: Optional[EmailBrand] = None,
    ) -> bool:
        """
        Send a notification email to a user

        Args:
            user_email: Recipient email address
            notification: Notification object
            context: Additional context for the email template
            brand: Sender identity and link host. Defaults to the BenGER
                brand, which keeps the mailer's configured From address.

        Returns:
            True if email was sent successfully, False otherwise
        """
        if not self.mail_enabled:
            logger.debug("Email not sent: Mail service is disabled")
            return False

        # notification.type can be a NotificationType enum OR a plain
        # string (send_notification_batch_task hydrates an unattached
        # Notification with `type=notif_dict["type"]` from the JSON
        # payload; SQLAlchemy doesn't coerce until commit and we never
        # add this instance to the session). template_for() handles both.
        type_value = (
            notification.type.value
            if hasattr(notification.type, "value")
            else (notification.type if isinstance(notification.type, str) else "general")
        )

        if brand is None:
            brand = resolve_email_brand(None)

        template_context = {
            "notification": notification,
            "notification_type": type_value,
            "user_email": user_email,
            "brand": brand,
            "action_url": None,
            **(context or {}),
        }

        template_name = template_for(notification.type)

        # Only a brand with its own sender (Vertretbar) overrides From; the
        # BenGER brand leaves the mailer's configured address in place.
        sender: Dict[str, str] = {}
        if brand.from_address:
            sender["from_address"] = brand.from_address
        if brand.from_name:
            sender["from_name"] = brand.from_name

        try:
            # Render template
            subject, html_body = self._render_template(template_name, template_context)

            # Send email
            result = await asyncio.to_thread(self.mail_client.send_message,
                to=[user_email], subject=subject, html_body=html_body, **sender
            )

            if result.get("status") == "success":
                logger.info(f"Notification email sent to {mask_email(user_email)}")
                return True
            else:
                logger.error(f"Failed to send notification email: {result.get('error')}")
                return False

        except Exception as e:
            logger.error(f"Error sending notification email: {str(e)}")
            return False

    async def send_digest_email(
        self,
        user_email: str,
        notifications: List[Notification],
        digest_type: str = "daily",
    ) -> bool:
        """
        Send a digest email with multiple notifications

        Args:
            user_email: Recipient email address
            notifications: List of notifications to include
            digest_type: Type of digest (daily, weekly)

        Returns:
            True if email was sent successfully, False otherwise
        """
        if not self.mail_enabled:
            logger.debug("Email not sent: Mail service is disabled")
            return False

        if not notifications:
            logger.info(f"No notifications to send in {digest_type} digest")
            return True

        # Group notifications by type
        grouped = {}
        for notification in notifications:
            type_key = notification.type.value if notification.type else "other"
            if type_key not in grouped:
                grouped[type_key] = []
            grouped[type_key].append(notification)

        # Build template context
        template_context = {
            "user_email": user_email,
            "digest_type": digest_type,
            "notifications": notifications,
            "grouped_notifications": grouped,
            "notification_count": len(notifications),
        }

        try:
            # Render digest template
            subject, html_body = self._render_template("digest.html", template_context)

            # Override subject with digest-specific one
            subject = (
                f"Your {digest_type.capitalize()} BenGER Digest - {len(notifications)} Updates"
            )

            # Send email
            result = await asyncio.to_thread(self.mail_client.send_message,
                to=[user_email], subject=subject, html_body=html_body
            )

            if result.get("status") == "success":
                logger.info(f"{digest_type.capitalize()} digest sent to {mask_email(user_email)}")
                return True
            else:
                logger.error(f"Failed to send digest email: {result.get('error')}")
                return False

        except Exception as e:
            logger.error(f"Error sending digest email: {str(e)}")
            return False

    async def send_test_email(self, user_email: str, user_name: str = "Test User") -> bool:
        """
        Send a test email to verify configuration

        Args:
            user_email: Recipient email address
            user_name: Name of the recipient

        Returns:
            True if email was sent successfully, False otherwise
        """
        if not self.mail_enabled:
            logger.debug("Email not sent: Mail service is disabled")
            return False

        subject = "BenGER Email Test"
        # Every interpolated value is escaped: the name is user-controlled.
        e_user_name = _escape_name(user_name)
        html_body = f"""
        <html>
        <body style="font-family: Arial, sans-serif; padding: 20px;">
            <h2>Hello {e_user_name}!</h2>
            <p>This is a test email from BenGER to verify that our email service is working correctly.</p>
            <p>If you're receiving this email, it means our mail server is configured properly.</p>
            <p style="color: #666; font-size: 12px; margin-top: 30px;">
                Sent from BenGER Platform
            </p>
        </body>
        </html>
        """

        try:
            result = await asyncio.to_thread(self.mail_client.send_message,
                to=[user_email], subject=subject, html_body=html_body
            )

            if result.get("status") == "success":
                logger.info(f"Test email sent to {mask_email(user_email)}")
                return True
            else:
                logger.error(f"Failed to send test email: {result.get('error')}")
                return False

        except Exception as e:
            logger.error(f"Error sending test email: {str(e)}")
            return False

    def build_invitation_email(
        self,
        *,
        organization_name: str,
        inviter_name: str,
        role: str,
        invitation_url: str,
        brand_name: str = "BenGER",
        brand_tagline: str = (
            "BenGER is a comprehensive evaluation framework for Large Language "
            "Models in the German legal domain."
        ),
        language: str = "en",
    ) -> tuple[str, str]:
        """Render the invitee org-invitation email -> (subject, html_body).

        Invitee HTML: services/shared/email_templates/email/invitation_recipient
        (``_de`` for German, ``_fr`` for French). Not to be confused with organization_invite.html,
        the org-admin notification email. ``brand_name``/``brand_tagline``/
        ``language`` make the copy host-aware (German Vertretbar on
        vertretbar.net); the defaults preserve the BenGER English wording.
        """
        template = _localized_template("invitation_recipient", language, fallback="en")
        return self._render_template(
            template,
            {
                "organization_name": organization_name,
                "inviter_name": inviter_name,
                "role": role,
                "invitation_url": invitation_url,
                "brand_name": brand_name,
                "brand_tagline": brand_tagline,
            },
        )

    def build_account_activation_email(
        self,
        *,
        activation_url: str,
        brand_name: str = "BenGER",
        frontend_host: str = "",
        language: str = "en",
        expiry_days: int = 7,
    ) -> tuple[str, str]:
        """Render the account-activation email -> (subject, html_body).

        First-contact mail for passwordless LTI-provisioned accounts, sent
        after the student agreed in the LMS consent step: sets a password via
        the /activate/<token> page. Template files
        account_activation(.html|_de.html|_fr.html) next to the invitation templates;
        the caller picks ``language`` (``account_activation.mail_language_for``:
        the user's language, German by default).
        """
        template = _localized_template("account_activation", language, fallback="en")
        return self._render_template(
            template,
            {
                "activation_url": activation_url,
                "brand_name": brand_name,
                "frontend_host": frontend_host,
                "expiry_days": expiry_days,
            },
            strict=True,
        )

    def build_account_link_confirmation_email(
        self,
        *,
        confirm_url: str,
        connection_name: str,
        organization_name: str,
        brand_name: str = "BenGER",
        frontend_host: str = "",
        language: str = "de",
        expiry_hours: int = 24,
    ) -> tuple[str, str]:
        """Render the account-link confirmation email -> (subject, html_body).

        Sent when someone starting an LMS activity asks to link that LMS
        sign-in to the existing account at this address (the email proof of
        owner decision D6). ``confirm_url`` opens /lti/link-confirm/<token>.

        The subject is static: ``connection_name`` and ``organization_name``
        are free text chosen by an org admin or an LMS, so they appear only in
        the (autoescaped) body, which also tells the reader to ignore the
        mail if they did not ask for it. Template files
        account_link_confirmation(.html|_de.html|_fr.html); German unless
        ``language`` is ``en`` or ``fr``.
        """
        template = _localized_template("account_link_confirmation", language, fallback="de")
        return self._render_template(
            template,
            {
                "confirm_url": confirm_url,
                "connection_name": connection_name,
                "organization_name": organization_name,
                "brand_name": brand_name,
                "frontend_host": frontend_host,
                "expiry_hours": expiry_hours,
            },
            strict=True,
        )

    def build_email_change_confirmation_email(
        self,
        *,
        confirm_url: str,
        new_email: str,
        user_name: Optional[str] = None,
        brand_name: str = "BenGER",
        frontend_host: str = "",
        language: str = "en",
        expiry_hours: int = 48,
    ) -> tuple[str, str]:
        """Render the email-change confirmation email -> (subject, html_body).

        Sent to the NEW address when a user changes their email on the profile
        page; ``confirm_url`` opens /confirm-email-change/<token>, where a
        button (not the page load) swaps the address in. The mail never names
        the current address: a mistyped new address must not learn it.
        Template files email_change_confirmation(.html|_de.html|_fr.html).
        """
        template = _localized_template("email_change_confirmation", language, fallback="en")
        return self._render_template(
            template,
            {
                "confirm_url": confirm_url,
                "new_email": new_email,
                # Stored names are already HTML-escaped by the profile
                # sanitiser; the template autoescapes once more.
                "user_name": html.unescape(user_name or ""),
                "brand_name": brand_name,
                "frontend_host": frontend_host,
                "expiry_hours": expiry_hours,
            },
            strict=True,
        )

    async def send_email_change_confirmation_email(
        self,
        *,
        to_email: str,
        confirm_url: str,
        user_name: Optional[str] = None,
        language: str = "en",
        from_address: Optional[str] = None,
        from_name: Optional[str] = None,
        brand_name: str = "BenGER",
        frontend_host: str = "",
        expiry_hours: int = 48,
    ) -> bool:
        """Send the email-change confirmation link to the new address.

        Returns True once the mail provider accepted the message.
        """
        if not self.mail_enabled:
            logger.debug("Email not sent: Mail service is disabled")
            return False

        try:
            subject, html_body = self.build_email_change_confirmation_email(
                confirm_url=confirm_url,
                new_email=to_email,
                user_name=user_name,
                brand_name=brand_name,
                frontend_host=frontend_host,
                language=language,
                expiry_hours=expiry_hours,
            )
            result = await asyncio.to_thread(
                self.mail_client.send_message,
                to=[to_email],
                subject=subject,
                html_body=html_body,
                from_address=from_address,
                from_name=from_name,
                disable_tracking=True,
                essential=True,
            )
            if result.get("status") == "success":
                logger.info(f"Email change confirmation sent to {mask_email(to_email)}")
                return True
            logger.error(f"Failed to send email change confirmation: {result.get('error')}")
            return False
        except Exception as e:
            logger.error(f"Error sending email change confirmation: {str(e)}")
            return False

    async def send_invitation_email(
        self,
        to_email: str,
        inviter_name: str,
        organization_name: str,
        invitation_url: str,
        role: str = "member",
    ) -> bool:
        """
        Send an organization invitation email

        Args:
            to_email: Invitee's email address
            inviter_name: Name of the person sending the invitation
            organization_name: Name of the organization
            invitation_url: URL to accept the invitation
            role: Role being offered

        Returns:
            True if email was sent successfully, False otherwise
        """
        if not self.mail_enabled:
            logger.debug("Email not sent: Mail service is disabled")
            return False

        subject, html_body = self.build_invitation_email(
            organization_name=organization_name,
            inviter_name=inviter_name,
            role=role,
            invitation_url=invitation_url,
        )

        try:
            result = await asyncio.to_thread(self.mail_client.send_message,
                to=[to_email],
                subject=subject,
                html_body=html_body,
                disable_tracking=True,
                essential=True,
            )

            if result.get("status") == "success":
                logger.info(f"Invitation email sent to {mask_email(to_email)}")
                return True
            else:
                logger.error(f"Failed to send invitation email: {result.get('error')}")
                return False

        except Exception as e:
            logger.error(f"Error sending invitation email: {str(e)}")
            return False

    async def send_verification_email(
        self,
        to_email: str,
        user_name: str,
        verification_link: str,
        language: str = "en",
        from_address: str = None,
        from_name: str = None,
        brand_name: str = "BenGER",
    ) -> bool:
        """
        Send email verification link

        Args:
            to_email: User's email address
            user_name: User's name
            verification_link: Email verification URL
            language: Language for the email (en/de/fr; anything else is en)

        Returns:
            True if email was sent successfully, False otherwise
        """
        if not self.mail_enabled:
            logger.debug("Email not sent: Mail service is disabled")
            return False

        # Every value interpolated into the HTML bodies is escaped: the name
        # is user-controlled (profile update), so raw markup there would let
        # anyone put their own links into a BenGER-signed mail.
        e_user_name = _escape_name(user_name)
        e_brand_name = html.escape(brand_name or "")
        e_link = html.escape(verification_link or "")

        if language == "fr":
            subject = f"Confirmez votre adresse e-mail pour {brand_name}"
            html_body = f"""
            <html>
            <body style="font-family: Arial, sans-serif; padding: 20px;">
                <h2>Bienvenue sur {e_brand_name}, {e_user_name} !</h2>
                <p>Veuillez confirmer votre adresse e-mail pour activer votre compte.</p>
                <p style="margin: 30px 0;">
                    <a href="{e_link}" style="background-color: #28a745; color: white; padding: 12px 24px; text-decoration: none; border-radius: 4px;">
                        Confirmer l'adresse e-mail
                    </a>
                </p>
                <p>Ou copiez ce lien dans votre navigateur :</p>
                <p style="color: #007bff;">{e_link}</p>
                <p style="color: #666; font-size: 12px; margin-top: 30px;">
                    Ce lien est valable 24 heures. Si vous n'avez pas demandé cet e-mail, vous pouvez l'ignorer.
                </p>
            </body>
            </html>
            """
        elif language == "de":
            subject = f"Bestätige deine E-Mail-Adresse für {brand_name}"
            html_body = f"""
            <html>
            <body style="font-family: Arial, sans-serif; padding: 20px;">
                <h2>Willkommen bei {e_brand_name}, {e_user_name}!</h2>
                <p>Bitte bestätige deine E-Mail-Adresse, um dein Konto zu aktivieren.</p>
                <p style="margin: 30px 0;">
                    <a href="{e_link}" style="background-color: #28a745; color: white; padding: 12px 24px; text-decoration: none; border-radius: 4px;">
                        E-Mail-Adresse bestätigen
                    </a>
                </p>
                <p>Oder kopiere diesen Link in deinen Browser:</p>
                <p style="color: #007bff;">{e_link}</p>
                <p style="color: #666; font-size: 12px; margin-top: 30px;">
                    Dieser Link ist 24 Stunden gültig. Falls du diese E-Mail nicht angefordert hast, kannst du sie ignorieren.
                </p>
            </body>
            </html>
            """
        else:
            subject = f"Verify your email address for {brand_name}"
            html_body = f"""
            <html>
            <body style="font-family: Arial, sans-serif; padding: 20px;">
                <h2>Welcome to {e_brand_name}, {e_user_name}!</h2>
                <p>Please verify your email address to activate your account.</p>
                <p style="margin: 30px 0;">
                    <a href="{e_link}" style="background-color: #28a745; color: white; padding: 12px 24px; text-decoration: none; border-radius: 4px;">
                        Verify Email Address
                    </a>
                </p>
                <p>Or copy and paste this link into your browser:</p>
                <p style="color: #007bff;">{e_link}</p>
                <p style="color: #666; font-size: 12px; margin-top: 30px;">
                    This link will expire in 24 hours. If you didn't request this email, you can safely ignore it.
                </p>
            </body>
            </html>
            """

        try:
            result = await asyncio.to_thread(self.mail_client.send_message,
                to=[to_email],
                subject=subject,
                html_body=html_body,
                from_address=from_address,
                from_name=from_name,
                disable_tracking=True,
                essential=True,
            )

            if result.get("status") == "success":
                logger.info(f"Verification email sent to {mask_email(to_email)}")
                return True
            else:
                logger.error(f"Failed to send verification email: {result.get('error')}")
                return False

        except Exception as e:
            logger.error(f"Error sending verification email: {str(e)}")
            return False

    async def send_password_reset_email(
        self,
        to_email: str,
        user_name: str,
        reset_link: str,
        language: str = "en",
        expiry_label: Optional[Dict[str, str]] = None,
    ) -> bool:
        """
        Send password reset email

        Args:
            to_email: User's email address
            user_name: User's name
            reset_link: Password reset URL
            language: Language for the email (en/de/fr; anything else is en)
            expiry_label: Optional ``{"en": ..., "de": ..., "fr": ...}`` override
                for the "this link expires in N" copy. Defaults to the platform
                value of 24 hours / 24 Stunden / 24 heures. The worker copy historically said
                "1 hour"/"1 Stunde"; pass ``{"en": "1 hour", "de": "1 Stunde"}``
                to reproduce that wording for callers that mint short-lived
                reset links.

        Returns:
            True if email was sent successfully, False otherwise
        """
        if not self.mail_enabled:
            logger.debug("Email not sent: Mail service is disabled")
            return False

        labels = {"en": "24 hours", "de": "24 Stunden", "fr": "24 heures"}
        if expiry_label:
            labels.update(expiry_label)

        # Every value interpolated into the HTML bodies is escaped (see
        # send_verification_email).
        e_user_name = _escape_name(user_name)
        e_link = html.escape(reset_link or "")
        e_labels = {k: html.escape(str(v)) for k, v in labels.items()}

        if language == "fr":
            subject = "Réinitialiser votre mot de passe BenGER"
            html_body = f"""
            <html>
            <body style="font-family: Arial, sans-serif; padding: 20px;">
                <h2>Bonjour {e_user_name},</h2>
                <p>Vous avez demandé la réinitialisation de votre mot de passe.</p>
                <p style="margin: 30px 0;">
                    <a href="{e_link}" style="background-color: #dc3545; color: white; padding: 12px 24px; text-decoration: none; border-radius: 4px;">
                        Réinitialiser le mot de passe
                    </a>
                </p>
                <p>Ou copiez ce lien dans votre navigateur :</p>
                <p style="color: #007bff;">{e_link}</p>
                <p style="color: #666; font-size: 12px; margin-top: 30px;">
                    Ce lien est valable {e_labels["fr"]}. Si vous n'êtes pas à l'origine de cette demande, vous pouvez ignorer cet e-mail.
                </p>
            </body>
            </html>
            """
        elif language == "de":
            subject = "Passwort zurücksetzen für BenGER"
            html_body = f"""
            <html>
            <body style="font-family: Arial, sans-serif; padding: 20px;">
                <h2>Hallo {e_user_name},</h2>
                <p>Du hast angefordert, dein Passwort zurückzusetzen.</p>
                <p style="margin: 30px 0;">
                    <a href="{e_link}" style="background-color: #dc3545; color: white; padding: 12px 24px; text-decoration: none; border-radius: 4px;">
                        Passwort zurücksetzen
                    </a>
                </p>
                <p>Oder kopiere diesen Link in deinen Browser:</p>
                <p style="color: #007bff;">{e_link}</p>
                <p style="color: #666; font-size: 12px; margin-top: 30px;">
                    Dieser Link ist {e_labels["de"]} gültig. Falls du diese Anfrage nicht gestellt hast, kannst du diese E-Mail ignorieren.
                </p>
            </body>
            </html>
            """
        else:
            subject = "Reset your password for BenGER"
            html_body = f"""
            <html>
            <body style="font-family: Arial, sans-serif; padding: 20px;">
                <h2>Hello {e_user_name},</h2>
                <p>You requested to reset your password.</p>
                <p style="margin: 30px 0;">
                    <a href="{e_link}" style="background-color: #dc3545; color: white; padding: 12px 24px; text-decoration: none; border-radius: 4px;">
                        Reset Password
                    </a>
                </p>
                <p>Or copy and paste this link into your browser:</p>
                <p style="color: #007bff;">{e_link}</p>
                <p style="color: #666; font-size: 12px; margin-top: 30px;">
                    This link will expire in {e_labels["en"]}. If you didn't request this, you can safely ignore this email.
                </p>
            </body>
            </html>
            """

        try:
            result = await asyncio.to_thread(self.mail_client.send_message,
                to=[to_email],
                subject=subject,
                html_body=html_body,
                disable_tracking=True,
                essential=True,
            )

            if result.get("status") == "success":
                logger.info(f"Password reset email sent to {mask_email(to_email)}")
                return True
            else:
                logger.error(f"Failed to send password reset email: {result.get('error')}")
                return False

        except Exception as e:
            logger.error(f"Error sending password reset email: {str(e)}")
            return False


# Global email service instance. Construction never queries the database, so
# importing this module is side-effect free for both the api and the workers.
email_service = EmailService()


# Convenience functions for backward compatibility
async def send_notification_email(
    user_email: str,
    notification: Notification,
    context: Optional[Dict[str, Any]] = None,
    brand: Optional[EmailBrand] = None,
) -> bool:
    """Send notification email using global email service"""
    return await email_service.send_notification_email(
        user_email, notification, context, brand=brand
    )


async def send_digest_email(
    user_email: str, notifications: List[Notification], digest_type: str = "daily"
) -> bool:
    """Send digest email using global email service"""
    return await email_service.send_digest_email(user_email, notifications, digest_type)


async def test_email_service() -> bool:
    """Test email service configuration"""
    return await email_service.test_connection()
