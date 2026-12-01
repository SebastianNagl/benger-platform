"""
Auth cookie scope.

The session cookies (``access_token``, ``refresh_token``) and the readable
``benger_session_origin`` marker are host-only: the API never sends a
``Domain`` attribute, so a browser only returns them to the exact host that
received them and never to sister hosts such as ``storage.`` or
``staging.`` under the same apex.

Older releases scoped these cookies to the whole apex
(``Domain=.what-a-benger.net``). Browsers keep such a cookie next to the new
host-only one until it expires, and keep sending it to every subdomain. While
``LEGACY_COOKIE_DOMAIN`` is set (a comma-separated list of the old domains),
login, refresh and logout responses therefore also send an expiring copy of
each cookie for every legacy domain, which makes the browser drop the old
domain-wide cookie. A browser ignores a legacy domain its current host does
not belong to, so one list can name the domains of every host family the
deployment serves.

Every session cookie is written through this module, by the platform's login,
refresh and logout and by overlays that open or drop a session (an LMS
launch, for example): :func:`set_session_cookies`,
:func:`clear_session_cookies` and the marker helpers in
``auth_module/session_origin.py``. They share one Secure rule,
:func:`cookie_secure`.
"""

from typing import Optional

from fastapi import Request, Response

from auth_module.session_origin import SESSION_ORIGIN_COOKIE

SESSION_TOKEN_COOKIES = ("access_token", "refresh_token")

# HttpOnly per cookie, as the cookies are set (the marker is readable).
_HTTPONLY = {
    "access_token": True,
    "refresh_token": True,
    SESSION_ORIGIN_COOKIE: False,
}


def legacy_cookie_domains() -> list[str]:
    """The configured legacy cookie domains, in order, without blanks."""
    from app.core.config import get_settings

    raw = get_settings().legacy_cookie_domain or ""
    domains: list[str] = []
    for part in raw.split(","):
        domain = part.strip()
        if domain and domain not in domains:
            domains.append(domain)
    return domains


def request_is_https(request: Optional[Request]) -> bool:
    """Whether the browser reached us over https: the first
    ``X-Forwarded-Proto`` value set by the reverse proxy, else the request
    URL's scheme."""
    if request is None:
        return False
    headers = getattr(request, "headers", None) or {}
    proto = (headers.get("x-forwarded-proto") or "").split(",")[0].strip()
    if not proto:
        proto = str(getattr(getattr(request, "url", None), "scheme", "") or "")
    return proto.lower() == "https"


def cookie_secure(request: Optional[Request] = None) -> bool:
    """The one Secure rule for the session cookies and the cookies that
    travel with them: always in production, and on any https request (a
    staging or dev stack behind TLS). A browser drops a Secure cookie sent
    over plain http, so http development keeps working."""
    from app.core.config import get_settings

    return get_settings().is_production or request_is_https(request)


def set_session_cookies(
    response: Response,
    token_response,
    request: Optional[Request] = None,
    *,
    refresh_max_age: Optional[int] = None,
) -> None:
    """Set the HttpOnly ``access_token`` cookie and, when ``token_response``
    carries one, the ``refresh_token`` cookie (host-only, SameSite=Lax,
    Path=/). Legacy domain-wide copies of both are expired first.

    ``refresh_max_age`` overrides the refresh cookie's lifetime (a rotated
    refresh token lives only as long as the session it continues); the
    default is the full refresh token lifetime. SameSite=Lax is enough for
    an LMS launch too: its cross-site POST is a top-level navigation, which
    may set cookies.
    """
    from auth_module.config import ACCESS_TOKEN_EXPIRE_MINUTES, REFRESH_TOKEN_EXPIRE_DAYS

    expire_legacy_cookies(response, SESSION_TOKEN_COOKIES, request)
    secure = cookie_secure(request)
    response.set_cookie(
        key="access_token",
        value=token_response.access_token,
        max_age=ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )
    if token_response.refresh_token:
        if refresh_max_age is None:
            refresh_max_age = REFRESH_TOKEN_EXPIRE_DAYS * 24 * 60 * 60
        response.set_cookie(
            key="refresh_token",
            value=token_response.refresh_token,
            max_age=refresh_max_age,
            httponly=True,
            secure=secure,
            samesite="lax",
            path="/",
        )


def delete_session_cookie(
    response: Response, name: str, request: Optional[Request] = None
) -> None:
    """Drop one session cookie with the attributes it was set with."""
    response.delete_cookie(
        key=name,
        httponly=_HTTPONLY.get(name, True),
        secure=cookie_secure(request),
        samesite="lax",
        path="/",
    )


def clear_session_cookies(response: Response, request: Optional[Request] = None) -> None:
    """End the browser's session (the logout contract): drop both token
    cookies and the session-origin marker, plus their legacy domain-wide
    copies."""
    for name in (*SESSION_TOKEN_COOKIES, SESSION_ORIGIN_COOKIE):
        delete_session_cookie(response, name, request)
    expire_legacy_cookies(response, request=request)


def expire_legacy_cookies(
    response: Response,
    names: tuple[str, ...] = (*SESSION_TOKEN_COOKIES, SESSION_ORIGIN_COOKIE),
    request: Optional[Request] = None,
) -> None:
    """Send ``Max-Age=0`` copies of ``names`` for every legacy domain.

    Call it before setting the new host-only cookies on the same response:
    some cookie stores treat a host-only cookie and a domain cookie for the
    same apex as one entry, so an expiring copy sent after the new cookie
    could remove the new one.
    """
    domains = legacy_cookie_domains()
    if not domains:
        return
    secure = cookie_secure(request)
    for domain in domains:
        for name in names:
            response.delete_cookie(
                key=name,
                path="/",
                domain=domain,
                secure=secure,
                httponly=_HTTPONLY.get(name, True),
                samesite="lax",
            )
