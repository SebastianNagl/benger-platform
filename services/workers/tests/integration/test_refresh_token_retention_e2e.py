"""The refresh-token retention task against the test database.

A sign-in session's refresh token records the browser and the client
address. The task deletes a token one day after it expired; a token that
expired more recently, or is still valid, stays.
"""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
import tasks
from models import RefreshToken
from sqlalchemy import insert

pytestmark = [pytest.mark.integration, pytest.mark.database]


def _token(db, user_id, expires_at):
    token_id = str(uuid.uuid4())
    db.execute(
        insert(RefreshToken.__table__).values(
            id=token_id,
            token_hash=uuid.uuid4().hex,
            user_id=user_id,
            expires_at=expires_at,
            is_active=True,
        )
    )
    return token_id


def test_deletes_only_tokens_expired_more_than_a_day_ago(db_conn, make_user):
    user = make_user()
    now = datetime.now(timezone.utc)
    expired_two_days_ago = _token(db_conn, user.id, now - timedelta(days=2))
    expired_an_hour_ago = _token(db_conn, user.id, now - timedelta(hours=1))
    still_valid = _token(db_conn, user.id, now + timedelta(days=7))
    db_conn.commit()

    result = tasks.cleanup_expired_refresh_tokens.run()

    db_conn.expire_all()
    remaining = {
        token_id
        for (token_id,) in db_conn.query(RefreshToken.id).filter(
            RefreshToken.user_id == user.id
        )
    }
    assert remaining == {expired_an_hour_ago, still_valid}
    assert expired_two_days_ago not in remaining
    assert result["deleted"] >= 1
