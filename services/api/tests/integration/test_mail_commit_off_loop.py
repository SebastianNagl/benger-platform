"""The mail coroutines run every sync-session statement in a worker thread.

``send_verification_email`` and ``send_password_reset_email`` write a token on
the request's sync session and then await the mail provider. The commit runs
in a worker thread; a sync session expires the user on commit, so reading
``user.email`` afterwards would run a refresh SELECT on the event loop thread
and hold a transaction open across the provider call. A
``before_cursor_execute`` listener records the thread of every statement, and
none may run on the loop thread; and while the provider is awaited the
session holds no transaction.
"""

import threading
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import event

from models import User


@pytest.fixture
def user(test_db):
    u = User(
        id=f"mail-off-loop-{datetime.now(timezone.utc).timestamp()}",
        username="mail-off-loop",
        email="mail-off-loop@example.com",
        name="Mail Off Loop",
        hashed_password="x",
        is_active=True,
        email_verified=False,
    )
    test_db.add(u)
    test_db.commit()
    test_db.refresh(u)
    return u


@pytest.fixture
def statement_threads(test_db):
    threads = []
    engine = test_db.get_bind().engine

    def _record(conn, cursor, statement, parameters, context, executemany):
        threads.append(threading.get_ident())

    event.listen(engine, "before_cursor_execute", _record)
    yield threads
    event.remove(engine, "before_cursor_execute", _record)


@pytest.mark.integration
async def test_verification_mail_runs_no_statement_on_the_loop(
    test_db, user, statement_threads
):
    from auth_module.email_verification import email_verification_service

    loop_thread = threading.get_ident()
    open_at_send = []
    sender = AsyncMock(side_effect=lambda **kw: open_at_send.append(test_db.in_transaction()) or True)
    with patch.object(email_verification_service.email_service, "send_verification_email", sender):
        assert await email_verification_service.send_verification_email(db=test_db, user=user)

    assert sender.await_args.kwargs["to_email"] == "mail-off-loop@example.com"
    assert open_at_send == [False]
    assert statement_threads, "the token write must reach the database"
    assert loop_thread not in statement_threads


@pytest.mark.integration
async def test_password_reset_mail_runs_no_statement_on_the_loop(
    test_db, user, statement_threads
):
    from auth_module.password_reset import password_reset_service

    loop_thread = threading.get_ident()
    open_at_send = []
    with patch("email_service.EmailService") as service_cls:
        service_cls.return_value.send_password_reset_email = AsyncMock(
            side_effect=lambda **kw: open_at_send.append(test_db.in_transaction()) or True
        )
        assert await password_reset_service.send_password_reset_email(
            db=test_db, user=user, base_url="https://example.com"
        )

    sent = service_cls.return_value.send_password_reset_email.await_args.kwargs
    assert sent["to_email"] == "mail-off-loop@example.com"
    assert sent["user_name"] == "Mail Off Loop"
    assert open_at_send == [False]
    assert statement_threads, "the token write must reach the database"
    assert loop_thread not in statement_threads
