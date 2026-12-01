"""
Session origin marker.

A session opened somewhere other than the password login (an overlay's LMS
launch, for example) can carry a readable ``benger_session_origin`` cookie
next to the HttpOnly token cookies, so the frontend can tell such sessions
apart (the onboarding tour stays quiet in them). The overlay that opens the
session sets the cookie (:func:`set_session_origin`); the platform owns its end of life: the password
login and the logouts clear it, so a regular sign-in is never mistaken for
one. Token refreshes leave it alone. The cookie is host-only like the
session cookies (auth_module/auth_cookies.py).
"""

from typing import Optional

from fastapi import Request, Response

SESSION_ORIGIN_COOKIE = "benger_session_origin"


def set_session_origin(
    response: Response, origin: str, request: Optional[Request] = None
) -> None:
    """Mark the session as opened by ``origin`` (``"lti"`` for an LMS
    launch). Readable by the frontend, it lives as long as the refresh
    token."""
    from auth_module.auth_cookies import cookie_secure
    from auth_module.config import REFRESH_TOKEN_EXPIRE_DAYS

    response.set_cookie(
        key=SESSION_ORIGIN_COOKIE,
        value=origin,
        max_age=REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60,
        httponly=False,
        secure=cookie_secure(request),
        samesite="lax",
        path="/",
    )


def clear_session_origin(response: Response, request: Optional[Request] = None) -> None:
    """Drop the marker with the attributes it was set with."""
    from auth_module.auth_cookies import delete_session_cookie

    delete_session_cookie(response, SESSION_ORIGIN_COOKIE, request)
