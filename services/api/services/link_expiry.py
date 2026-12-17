"""The expiry rule of invite links and project share links.

A link is created either without an expiry date (it stays valid until it is
revoked or used up) or with one at least a day ahead. Clients send the end of
the chosen day, so "tomorrow" always lands a day or more ahead; the few
minutes of grace absorb clock skew and the second dropped by an end-of-day
time of ``23:59:59``. A date in the past is refused as such.
"""

from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import HTTPException, status

#: Shortest validity a new expiry date may give a link.
MIN_VALIDITY = timedelta(days=1)
MIN_VALIDITY_DAYS = 1
_GRACE = timedelta(minutes=5)


def checked_expiry(
    expires_at: Optional[datetime], now: Optional[datetime] = None
) -> Optional[datetime]:
    """``expires_at`` as an aware datetime, or None for a link without expiry.

    400 ``{"code": "expiry_in_past"}`` for a time not in the future, 400
    ``{"code": "expiry_too_soon", "min_days": 1}`` for one less than a day
    ahead.
    """
    if expires_at is None:
        return None
    now = now or datetime.now(timezone.utc)
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= now:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "expiry_in_past"},
        )
    if expires_at < now + MIN_VALIDITY - _GRACE:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "expiry_too_soon", "min_days": MIN_VALIDITY_DAYS},
        )
    return expires_at
