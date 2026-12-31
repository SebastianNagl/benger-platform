"""
FastAPI dependencies for authentication

This module contains FastAPI dependency functions for authentication and authorization
"""

import weakref
from typing import Optional

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from database import get_async_db, get_db, is_database_unavailable
from .user_service import get_user_by_id, get_user_by_id_async

from .models import User
from .principal import extract_api_key, get_principal, session_principal
from .service import (
    db_user_to_user,
    is_service_account,
    session_token_from_header,
    verify_token_cookie_or_header,
)

#: Paths under this prefix form the public, key-capable API.
V1_PATH_PREFIX = "/api/v1/"


def _request_path(request) -> Optional[str]:
    """The request path without the app's root_path, or None (Mock requests)."""
    scope = getattr(request, "scope", None)
    root = None
    if isinstance(scope, dict):
        path = scope.get("path")
        root = scope.get("root_path")
    else:
        try:
            path = request.url.path
        except Exception:
            return None
    if not isinstance(path, str):
        return None
    if isinstance(root, str) and root and path.startswith(root):
        path = path[len(root):] or "/"
    return path


def _is_v1_path(path: Optional[str]) -> bool:
    return isinstance(path, str) and (path.startswith(V1_PATH_PREFIX) or path == "/api/v1")


def _set_principal(request, principal) -> None:
    try:
        request.state.principal = principal
    except Exception:  # pragma: no cover - requests without state
        pass


#: Scope that lets a superadmin's personal key keep superadmin rights.
SUPERADMIN_SCOPE = "admin:platform"


def key_keeps_superadmin(principal) -> bool:
    """A key acts as superadmin only with ``admin:platform`` (grantable to
    superadmins' personal keys alone); the owner's flag is not enough."""
    from app.core.scopes import scopes_satisfied

    return principal is not None and scopes_satisfied(principal.scopes, (SUPERADMIN_SCOPE,))


def _key_user(user: User, principal) -> User:
    if user.is_superadmin and not key_keeps_superadmin(principal):
        user = user.model_copy(update={"is_superadmin": False})
    return user


def _gate_user(request) -> Optional[User]:
    state = getattr(request, "state", None)
    user = getattr(state, "key_gate_user", None) if state is not None else None
    return user if isinstance(user, User) else None


def _non_v1_key_user(request) -> User:
    """Outside ``/api/v1``, ``middleware/key_gate.py`` already checked the
    key, the route's rule, the scopes and the projects, and left the user on
    ``request.state.key_gate_user``; without that the route is closed to keys."""
    user = _gate_user(request)
    principal = get_principal(request)
    if user is None or principal is None or not principal.is_api_key:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail={
                "code": "api_key_not_allowed_here",
                "message": "Access keys cannot be used on this endpoint",
            },
            headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
        )
    return _key_user(user, principal)


def _authenticate_api_key(request, db: Session, plain: str) -> User:
    """Resolve an access key to its user.

    On ``/api/v1`` the key is checked here (the routes check scopes
    themselves); elsewhere see :func:`_non_v1_key_user`."""
    path = _request_path(request)
    if not _is_v1_path(path):
        return _non_v1_key_user(request)

    from services.api_key_service import authenticate_api_key_sync

    auth = authenticate_api_key_sync(db, plain, path=path)
    _set_principal(request, auth.principal)
    return _key_user(db_user_to_user(auth.user), auth.principal)


async def _authenticate_api_key_async(request, db: AsyncSession, plain: str) -> User:
    """Async twin of :func:`_authenticate_api_key`."""
    path = _request_path(request)
    if not _is_v1_path(path):
        return _non_v1_key_user(request)

    from services.api_key_service import authenticate_api_key

    auth = await authenticate_api_key(db, plain, path=path)
    _set_principal(request, auth.principal)
    user = await db.run_sync(lambda _session: db_user_to_user(auth.user))
    return _key_user(user, auth.principal)


def _session_idle(db) -> bool:
    """True when ``db`` (a Session or an AsyncSession) has no open
    transaction and no unflushed changes, i.e. nothing ran on it yet in this
    request. Mocks and ``None`` answer False (their ``in_transaction()`` is
    truthy or missing)."""
    in_tx = getattr(db, "in_transaction", None)
    if not callable(in_tx):
        return False
    try:
        if in_tx():
            return False
        return not (db.new or db.dirty or db.deleted)
    except Exception:
        return False


def _auth_read_to_end(db, began_idle: bool) -> bool:
    """Whether :func:`_end_auth_read` should commit: the lookup was the first
    thing to touch the session and left no changes behind."""
    if not began_idle:
        return False
    return not (db.new or db.dirty or db.deleted) and db.in_transaction()


def _log_auth_read_end_failure(exc: BaseException) -> None:  # pragma: no cover
    import logging

    logging.getLogger(__name__).debug("auth read transaction end failed: %s", exc)


def _end_auth_read(db, began_idle: bool) -> None:
    """End the transaction the user lookup itself opened.

    The user lookup runs on the request's own session (the cached
    ``get_db`` or ``get_async_db`` one), so without this every request held a
    pooled connection idle in transaction (AccessShareLock on ``users`` and
    ``organization_memberships``) for its whole duration, SSE streams and
    provider calls included. When the lookup was the first thing to touch the
    session (``began_idle``) and left no changes behind, the transaction
    holds nothing but our SELECTs, so committing it is a no-op that returns
    the connection to the pool; a handler that uses ``db`` afterwards simply
    begins a new transaction. ``expire_on_commit`` is suspended for this one
    commit so the rows already loaded stay as they are (the caller only keeps
    the Pydantic ``User``). If anything else ran on the session first, it is
    left untouched.
    """
    try:
        if not _auth_read_to_end(db, began_idle):
            return
        previous = db.expire_on_commit
        db.expire_on_commit = False
        try:
            db.commit()
        finally:
            db.expire_on_commit = previous
    except Exception as exc:  # pragma: no cover - connection already broken
        _log_auth_read_end_failure(exc)


async def _end_auth_read_async(db: AsyncSession, began_idle: bool) -> None:
    """Async twin of :func:`_end_auth_read`."""
    try:
        if not _auth_read_to_end(db, began_idle):
            return
        sync_session = db.sync_session
        previous = sync_session.expire_on_commit
        sync_session.expire_on_commit = False
        try:
            await db.commit()
        finally:
            sync_session.expire_on_commit = previous
    except Exception as exc:  # pragma: no cover - connection already broken
        _log_auth_read_end_failure(exc)


def _limit_bearer_request(request, header_first: bool, user: User) -> None:
    """``BEARER_TOKEN_RPM``: count a request whose session token came from
    the Authorization header (scripts; the browser uses the cookie) and 429
    above the limit (``services/usage_limits.py``)."""
    if not session_token_from_header(request, header_first=header_first):
        return
    from services.usage_limits import enforce_bearer_rate_limit

    enforce_bearer_rate_limit(request, user)


async def _limit_bearer_request_async(request, header_first: bool, user: User) -> None:
    """Async twin of :func:`_limit_bearer_request`."""
    if not session_token_from_header(request, header_first=header_first):
        return
    from services.usage_limits import enforce_bearer_rate_limit_async

    await enforce_bearer_rate_limit_async(request, user)


#: Detail of the 503 an authentication check answers while the database is
#: unreachable.
AUTH_UNAVAILABLE_DETAIL = "Authentication temporarily unavailable, please retry"


def auth_unavailable_error() -> HTTPException:
    """The 503 for an authentication check that could not reach the database.

    Not a 401: the credentials may be fine, and a 401 makes the browser try a
    refresh and then send the user to the login page, which signed students
    out mid-exam during a PostgreSQL restart. The browser client repeats a 503
    instead (``lib/api/base.ts``).
    """
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=AUTH_UNAVAILABLE_DETAIL,
        headers={"Retry-After": "2"},
    )


def _log_auth_database_error(exc: BaseException) -> None:
    import logging

    first = str(exc).strip().splitlines()
    logging.getLogger(__name__).warning(
        "Authentication check could not reach the database (%s: %s)",
        type(exc).__name__,
        first[0] if first else "",
    )


def _key_auth_error(exc: Exception) -> Exception:
    """An unreachable database during a key check is the 503 of
    ``auth_unavailable_error``, not an unhandled 500."""
    if not isinstance(exc, HTTPException) and is_database_unavailable(exc):
        _log_auth_database_error(exc)
        return auth_unavailable_error()
    return exc


def _authenticate_api_key_or_503(request, db: Session, plain: str) -> User:
    """``_authenticate_api_key``, with an unreachable database as the 503 of
    ``auth_unavailable_error`` instead of an unhandled 500."""
    try:
        return _authenticate_api_key(request, db, plain)
    except Exception as exc:
        error = _key_auth_error(exc)
        if error is exc:
            raise
        raise error from exc


async def _authenticate_api_key_or_503_async(request, db: AsyncSession, plain: str) -> User:
    """Async twin of :func:`_authenticate_api_key_or_503`."""
    try:
        return await _authenticate_api_key_async(request, db, plain)
    except Exception as exc:
        error = _key_auth_error(exc)
        if error is exc:
            raise
        raise error from exc


# ---- The user behind a session token ---------------------------------------
#
# Outcome of the lookup: the Pydantic user, or why there is none.
_USER_MISSING = "missing"
_USER_INACTIVE = "inactive"


def _session_user_sync(request, db: Session, user_id: str):
    """Load ``user_id`` through the sync request session: the Pydantic
    ``User`` (and the caller's principal on the request), or
    ``_USER_MISSING`` / ``_USER_INACTIVE``. Deactivated, anonymized and
    service accounts count as inactive."""
    began_idle = _session_idle(db)
    try:
        db_user = get_user_by_id(db, user_id)
        if db_user is None:
            return _USER_MISSING
        if not db_user.is_active or is_service_account(db_user):
            return _USER_INACTIVE
        _set_principal(request, session_principal(db_user.id))
        return db_user_to_user(db_user)
    finally:
        _end_auth_read(db, began_idle)


async def _session_user_async(request, db: AsyncSession, user_id: str):
    """Async twin of :func:`_session_user_sync`, on the request's
    ``AsyncSession``."""
    began_idle = _session_idle(db)
    try:
        db_user = await get_user_by_id_async(db, user_id)
        if db_user is None:
            return _USER_MISSING
        if not db_user.is_active or is_service_account(db_user):
            return _USER_INACTIVE
        _set_principal(request, session_principal(db_user.id))
        # The conversion loads the memberships (one SELECT); run_sync does
        # that on the same asyncpg connection.
        return await db.run_sync(lambda _session: db_user_to_user(db_user))
    finally:
        await _end_auth_read_async(db, began_idle)


def _token_user_id(request, header_first: bool) -> Optional[str]:
    """The ``user_id`` of the request's session token (cookie first; header
    first on ``/api/v1``). Raises the 401 of an invalid or missing token."""
    payload = verify_token_cookie_or_header(request, header_first=header_first)
    return payload.get("user_id")


def _optional_user_from(outcome) -> Optional[User]:
    return outcome if isinstance(outcome, User) else None


def _unexpected_optional_auth_error(exc: Exception) -> Exception:
    # An unreachable database is not an anonymous caller: answering as one
    # would show a signed-in user the logged-out view.
    if is_database_unavailable(exc):
        _log_auth_database_error(exc)
        return auth_unavailable_error()
    return exc


def get_current_user_sync(request: Request, db: Session) -> Optional[User]:
    """:func:`get_current_user` on a sync session, for sync callers."""
    api_key = extract_api_key(request)
    if api_key is not None:
        return _authenticate_api_key_or_503(request, db, api_key)
    header_first = _is_v1_path(_request_path(request))
    try:
        user_id = _token_user_id(request, header_first)
        if user_id is None:
            return None
        user = _optional_user_from(_session_user_sync(request, db, user_id))
    except HTTPException:
        # Return None for optional auth instead of raising exception
        return None
    except Exception as exc:
        error = _unexpected_optional_auth_error(exc)
        if error is exc:
            raise
        raise error from exc
    if user is None:
        return None
    # Outside the try: a 429 must reach the client, not degrade to anonymous.
    _limit_bearer_request(request, header_first, user)
    return user


async def get_current_user_async(request: Request, db: AsyncSession) -> Optional[User]:
    """:func:`get_current_user` on an ``AsyncSession``."""
    api_key = extract_api_key(request)
    if api_key is not None:
        return await _authenticate_api_key_or_503_async(request, db, api_key)
    header_first = _is_v1_path(_request_path(request))
    try:
        user_id = _token_user_id(request, header_first)
        if user_id is None:
            return None
        user = _optional_user_from(await _session_user_async(request, db, user_id))
    except HTTPException:
        return None
    except Exception as exc:
        error = _unexpected_optional_auth_error(exc)
        if error is exc:
            raise
        raise error from exc
    if user is None:
        return None
    await _limit_bearer_request_async(request, header_first, user)
    return user


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def _required_user_from(outcome, user_id: str) -> User:
    """The user of a lookup outcome, or the 401 that ``require_user``
    answers for it."""
    import logging

    logger = logging.getLogger(__name__)
    if outcome == _USER_MISSING:
        logger.warning(f"User not found in database: {user_id}")
        raise _unauthorized("User not found")
    if outcome == _USER_INACTIVE:
        logger.warning(f"Inactive user attempted access: {user_id}")
        raise _unauthorized("Inactive user")
    return outcome


def _required_token_user_id(request, header_first: bool) -> str:
    import logging

    user_id = _token_user_id(request, header_first)
    if user_id is None:
        logging.getLogger(__name__).warning("Token validation failed: no user_id in payload")
        raise _unauthorized("Invalid authentication credentials")
    return user_id


def _require_user_error(exc: Exception) -> HTTPException:
    """The answer of ``require_user`` to an unexpected lookup failure."""
    # The database could not be reached (a PostgreSQL restart): the
    # credentials were never checked, so this is a retryable 503, not a 401
    # that ends the session in the browser.
    if is_database_unavailable(exc):
        _log_auth_database_error(exc)
        return auth_unavailable_error()
    import logging
    import traceback

    logger = logging.getLogger(__name__)
    logger.error(f"Authentication error - Exception type: {type(exc)}, Message: {str(exc)}")
    logger.error(f"Authentication error traceback: {traceback.format_exc()}")
    return _unauthorized("Could not validate credentials")


def require_user_sync(request: Request, db: Session) -> User:
    """:func:`require_user` on a sync session, for sync callers."""
    api_key = extract_api_key(request)
    if api_key is not None:
        return _authenticate_api_key_or_503(request, db, api_key)

    header_first = _is_v1_path(_request_path(request))
    try:
        user_id = _required_token_user_id(request, header_first)
        user = _required_user_from(_session_user_sync(request, db, user_id), user_id)
        _limit_bearer_request(request, header_first, user)
        return user
    except HTTPException:
        raise
    except Exception as e:
        raise _require_user_error(e) from e


async def require_user_async(request: Request, db: AsyncSession) -> User:
    """:func:`require_user` on an ``AsyncSession``."""
    api_key = extract_api_key(request)
    if api_key is not None:
        return await _authenticate_api_key_or_503_async(request, db, api_key)

    header_first = _is_v1_path(_request_path(request))
    try:
        user_id = _required_token_user_id(request, header_first)
        user = _required_user_from(await _session_user_async(request, db, user_id), user_id)
        await _limit_bearer_request_async(request, header_first, user)
        return user
    except HTTPException:
        raise
    except Exception as e:
        raise _require_user_error(e) from e


# ---- Which session the auth lookup uses -------------------------------------
#
# The auth dependencies take both request sessions; neither opens a
# connection before its first query. The lookup runs on the one the route
# itself works with, so a request checks out connections from one pool only:
# a route on ``get_async_db`` (or on no database at all) is authenticated on
# the event loop through its ``AsyncSession``, a route still on ``get_db`` in
# a worker thread through its sync session, as before.

#: Attribute that marks a dependency as one of the auth dependencies; their
#: own session parameters do not count as the route's database.
AUTH_DEPENDENCY_MARK = "__benger_auth_dependency__"

ASYNC_LANE = "async"
SYNC_LANE = "sync"

_route_lanes: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def auth_dependency(func):
    """Mark ``func`` as an auth dependency (see :data:`AUTH_DEPENDENCY_MARK`).
    Overlays mark their own wrappers around ``require_user`` the same way
    when the wrapper takes a session only for the lookup."""
    setattr(func, AUTH_DEPENDENCY_MARK, True)
    return func


def dependant_db_lane(dependant) -> str:
    """The lane of a FastAPI ``Dependant`` tree: :data:`SYNC_LANE` when it
    takes ``get_db`` and not ``get_async_db`` (the auth dependencies' own
    parameters left out), else :data:`ASYNC_LANE`."""
    takes_sync = takes_async = False
    stack = list(getattr(dependant, "dependencies", ()))
    while stack:
        sub = stack.pop()
        call = sub.call
        if call is get_db:
            takes_sync = True
        elif call is get_async_db:
            takes_async = True
        elif not getattr(call, AUTH_DEPENDENCY_MARK, False):
            stack.extend(sub.dependencies)
    return SYNC_LANE if takes_sync and not takes_async else ASYNC_LANE


def _route_lane(route, dependant) -> str:
    try:
        return _route_lanes[route]
    except (KeyError, TypeError):
        pass
    lane = dependant_db_lane(dependant)
    try:
        _route_lanes[route] = lane
    except TypeError:  # pragma: no cover - a route that takes no weakref
        pass
    return lane


def _only_sync_session_overridden(request) -> bool:
    """Whether the app replaces ``get_db`` but not ``get_async_db``
    (``app.dependency_overrides``). Only test setups do that: they put the
    caller into the sync override's transaction, which the real async engine
    cannot see, so the lookup follows the override. Production apps set no
    overrides."""
    app = getattr(request, "app", None)
    overrides = getattr(app, "dependency_overrides", None)
    if not isinstance(overrides, dict):
        return False
    return get_db in overrides and get_async_db not in overrides


def request_db_lane(request) -> str:
    """The lane of the route serving ``request`` (:func:`dependant_db_lane`),
    cached per route. Without a resolved FastAPI route (a bare Starlette
    route, a test double) the sync lane, the old behaviour; likewise when the
    app overrides only ``get_db`` (:func:`_only_sync_session_overridden`)."""
    scope = getattr(request, "scope", None)
    route = scope.get("route") if isinstance(scope, dict) else None
    dependant = getattr(route, "dependant", None)
    if dependant is None:
        return SYNC_LANE
    lane = _route_lane(route, dependant)
    if lane == ASYNC_LANE and _only_sync_session_overridden(request):
        return SYNC_LANE
    return lane


@auth_dependency
async def get_current_user(
    request: Request,
    db: Session = Depends(get_db),
    async_db: AsyncSession = Depends(get_async_db),
) -> Optional[User]:
    """
    Get current user from token (either cookie or header)
    Returns None if no valid token is provided (for optional auth), and for
    deactivated or anonymized accounts: an access token issued before the
    deactivation must not keep an open tab working until it expires.
    Handlers that need a user must turn None into a 401 (or use
    ``require_user``).

    An access key (``Authorization: Bearer bgr_...``) is checked first; a
    present but invalid key, or a key on a route closed to keys, raises 401
    instead of degrading to anonymous.

    The lookup runs on the session the route uses (see
    :func:`request_db_lane`); sync callers use :func:`get_current_user_sync`.
    """
    if request_db_lane(request) == ASYNC_LANE:
        return await get_current_user_async(request, async_db)
    return await run_in_threadpool(get_current_user_sync, request, db)


@auth_dependency
async def require_user(
    request: Request,
    db: Session = Depends(get_db),
    async_db: AsyncSession = Depends(get_async_db),
) -> User:
    """
    Require authenticated user (raises 401 if not authenticated)

    Accepts an access key (``Authorization: Bearer bgr_...``, checked first;
    outside ``/api/v1`` by ``middleware/key_gate.py``) or a session JWT (cookie first; header first on
    ``/api/v1``). Stores the caller's ``Principal`` on
    ``request.state.principal``. A session token read from the Authorization
    header counts against ``BEARER_TOKEN_RPM`` (429 ``rate_limited``).
    Answers 503 (``auth_unavailable_error``), not 401, when the user lookup
    fails because the database is unreachable.

    The lookup runs on the session the route uses (see
    :func:`request_db_lane`): the request's ``AsyncSession`` on the event
    loop, or its sync session in a worker thread. Sync callers use
    :func:`require_user_sync`.
    """
    if request_db_lane(request) == ASYNC_LANE:
        return await require_user_async(request, async_db)
    return await run_in_threadpool(require_user_sync, request, db)


async def require_superadmin(
    current_user: User = Depends(require_user), request: Request = None
) -> User:
    """
    Require superadmin user (raises 403 if not superadmin). An access key
    passes only with the ``admin:platform`` scope.
    """
    principal = get_principal(request) if request is not None else None
    if principal is not None and principal.is_api_key and not key_keeps_superadmin(principal):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Superadmin access required"
        )
    if not current_user.is_superadmin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="Superadmin access required"
        )
    return current_user


@auth_dependency
async def optional_user(
    request: Request,
    db: Session = Depends(get_db),
    async_db: AsyncSession = Depends(get_async_db),
) -> Optional[User]:
    """
    Get current user if authenticated, otherwise return None
    This is an alias for get_current_user for clarity
    """
    return await get_current_user(request, db, async_db)


#: 403 detail of :func:`require_org_admin_async`.
ORG_ADMIN_REQUIRED_DETAIL = "You do not have permission to manage this organization"


def _active_org_admin_criteria(user_id: str, org_id: str):
    from models import OrganizationMembership, OrganizationRole

    return (
        OrganizationMembership.user_id == user_id,
        OrganizationMembership.organization_id == org_id,
        OrganizationMembership.role == OrganizationRole.ORG_ADMIN,
        OrganizationMembership.is_active == True,  # noqa: E712
    )


async def is_org_admin_async(db, user, org_id: str) -> bool:
    """Whether ``user`` may administer the whole organization ``org_id``.

    The org-admin rule shared by the organization routers: a superadmin, or
    an active ORG_ADMIN membership in that organization. Group admins do not
    count (see ``auth_module.org_scope`` for the group-aware scope). A deactivated
    organization is not refused here; the routers answer for those with
    their own 404s.
    """
    if user is None:
        return False
    if getattr(user, "is_superadmin", False):
        return True
    from sqlalchemy import select

    from models import OrganizationMembership

    result = await db.execute(
        select(OrganizationMembership).where(*_active_org_admin_criteria(user.id, org_id))
    )
    return result.scalar_one_or_none() is not None


def is_org_admin_sync(db: Session, user, org_id: str) -> bool:
    """Sync twin of :func:`is_org_admin_async`."""
    if user is None:
        return False
    if getattr(user, "is_superadmin", False):
        return True
    from models import OrganizationMembership

    membership = (
        db.query(OrganizationMembership)
        .filter(*_active_org_admin_criteria(user.id, org_id))
        .first()
    )
    return membership is not None


async def require_org_admin_async(db, user, org_id: str) -> None:
    """403 unless :func:`is_org_admin_async` holds for ``org_id``."""
    if not await is_org_admin_async(db, user, org_id):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=ORG_ADMIN_REQUIRED_DETAIL
        )
