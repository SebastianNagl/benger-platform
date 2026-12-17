"""The expiry rule of invite links and project share links.

A link is created either without an expiry date (it stays valid until it is
revoked or used up) or with one at least a day ahead. Clients send the end of
the chosen day, so "tomorrow" lands a day or more ahead, except on the evening
before a spring-forward daylight saving switch, when that day has only 23
hours; the grace of a little over an hour absorbs that hour, clock skew and
the second dropped by an end-of-day time of ``23:59:59``. A new date on an
existing share link only has to lie in the future. A date in the past is
refused as such.
"""

from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException, status

#: Shortest validity a new link's expiry date may give it.
MIN_VALIDITY = timedelta(days=1)
MIN_VALIDITY_DAYS = 1
_GRACE = timedelta(minutes=65)


def checked_future_expiry(expires_at: datetime, now: Optional[datetime] = None) -> datetime:
    """``expires_at`` as an aware datetime; 400 ``{"code": "expiry_in_past"}``
    for a time not in the future."""
    now = now or datetime.now(timezone.utc)
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= now:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "expiry_in_past"},
        )
    return expires_at


def checked_new_link_expiry(
    expires_at: Optional[datetime], now: Optional[datetime] = None
) -> Optional[datetime]:
    """The expiry date of a link being created, or None for one without expiry.

    400 ``{"code": "expiry_in_past"}`` for a time not in the future, 400
    ``{"code": "expiry_too_soon", "min_days": 1}`` for one less than a day
    ahead.
    """
    if expires_at is None:
        return None
    now = now or datetime.now(timezone.utc)
    expires_at = checked_future_expiry(expires_at, now)
    if expires_at < now + MIN_VALIDITY - _GRACE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "expiry_too_soon", "min_days": MIN_VALIDITY_DAYS},
        )
    return expires_at
