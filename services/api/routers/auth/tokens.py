"""Auth: token refresh and logout handlers."""
from datetime import datetime, timezone

from fastapi.responses import JSONResponse

from auth_module.auth_cookies import (
    clear_session_cookies,
    delete_session_cookie,
    set_session_cookies,
)
from auth_module.dependencies import auth_unavailable_error
from auth_module.models import SessionResponse
from database import is_database_unavailable
from services.rate_limiter import get_client_ip

from ._common import *  # noqa: F401,F403  (binds _common.__all__ — the shared surface)


def _refused_refresh(request: Request, status_code: int, detail) -> JSONResponse:
    """A refused refresh that also deletes the refresh cookie, so the browser
    stops presenting a token that can never work again (an open tab would
    otherwise retry it on every reconnect). Returned rather than raised: a
    raised HTTPException discards cookies set on the injected response."""
    refused = JSONResponse(
        status_code=status_code,
        content={"detail": detail},
        headers=(
            {"WWW-Authenticate": "Bearer"}
            if status_code == status.HTTP_401_UNAUTHORIZED
            else None
        ),
    )
    delete_session_cookie(refused, "refresh_token", request)
    return refused


@router.post("/refresh", response_model=SessionResponse)
def refresh_token_endpoint(
    request: Request, response: Response, db: Session = Depends(get_db)
):
    """Mint a new access token from the refresh cookie and rotate the latter.

    Every successful call sets a new ``refresh_token`` cookie. A token
    replaced moments ago (a concurrent refresh, or a refresh whose answer the
    browser never got because a pod went away) is still honoured within the
    grace period and gets a replacement of its own, so the browser always
    ends up holding a live token; presented later it ends the whole session
    family (reuse detection, see ``services.refresh_token_service``). Like
    login, the body carries no token. While the database is unreachable the
    answer is 503 and the cookie stays.
    """
    # Get refresh token from cookie
    refresh_token = request.cookies.get("refresh_token")
    if not refresh_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token not found",
            headers={"WWW-Authenticate": "Bearer"},
        )

    # Extract request metadata for security tracking
    # The client address as login records it (rightmost X-Forwarded-For hop,
    # services.rate_limiter.client_ip_from_forwarded), not the socket peer,
    # which is the frontend's proxy.
    user_agent = request.headers.get("user-agent")
    ip_address = get_client_ip(request)

    # New access token and a new refresh token (a rotation, or the grace
    # replacement for a token rotated moments ago).
    try:
        token_response = refresh_access_token(
            refresh_token=refresh_token, db=db, user_agent=user_agent, ip_address=ip_address
        )
    except HTTPException as exc:
        if exc.status_code not in (
            status.HTTP_401_UNAUTHORIZED,
            status.HTTP_403_FORBIDDEN,
        ):
            raise
        return _refused_refresh(request, exc.status_code, exc.detail)
    except Exception as exc:
        # The database could not be reached (a PostgreSQL restart): nothing
        # was decided about the token, so the cookie stays and the browser
        # repeats the refresh (503) instead of signing the user out (it did
        # on the former 500).
        if not is_database_unavailable(exc):
            raise
        logger.warning(
            "Token refresh could not reach the database (%s)", type(exc).__name__
        )
        unavailable = auth_unavailable_error()
        return JSONResponse(
            status_code=unavailable.status_code,
            content={"detail": unavailable.detail},
            headers=unavailable.headers,
        )

    if not token_response:
        return _refused_refresh(
            request, status.HTTP_401_UNAUTHORIZED, "Invalid or expired refresh token"
        )

    # New access token cookie and the successor refresh token cookie
    # (rotation), which lives only as long as the session it continues.
    # Legacy domain-wide token cookies are expired first; the session-origin
    # marker is left alone, as refreshes always do.
    refresh_max_age = None
    if token_response.refresh_token:
        remaining = token_response.refresh_token_expires_at - datetime.now(timezone.utc)
        refresh_max_age = max(0, int(remaining.total_seconds()))
    set_session_cookies(response, token_response, request, refresh_max_age=refresh_max_age)

    # Shaped by response_model=SessionResponse: no token in the body.
    return {
        "token_type": token_response.token_type,
        "expires_in": token_response.expires_in,
        "user": token_response.user,
    }


@router.post("/logout")
async def logout(
    request: Request,
    response: Response,
    current_user: User = Depends(require_user),
    db: AsyncSession = Depends(get_async_db),
):
    """Logout endpoint that clears cookies and revokes refresh token"""
    from services.refresh_token_service import revoke_refresh_token_async

    # Get refresh token from cookie to revoke it
    refresh_token = request.cookies.get("refresh_token")
    if refresh_token:
        await revoke_refresh_token_async(db, refresh_token)

    clear_session_cookies(response, request)

    return {"message": "Logged out successfully"}


@router.post("/logout-all")
async def logout_all_devices(
    current_user: User = Depends(require_user),
    response: Response = None,
    db: AsyncSession = Depends(get_async_db),
    request: Request = None,
):
    """Logout from all devices by revoking all refresh tokens"""
    from services.refresh_token_service import revoke_user_tokens_async
    revoked_count = await revoke_user_tokens_async(db, str(current_user.id))

    if response:
        clear_session_cookies(response, request)

    return {
        "message": "Logged out from all devices successfully",
        "revoked_sessions": revoked_count,
    }
