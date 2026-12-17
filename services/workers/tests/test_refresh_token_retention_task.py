"""Retention beat task for expired sign-in sessions (refresh tokens)."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import tasks


class _FakeSession:
    def __init__(self, rowcounts):
        self.rowcounts = list(rowcounts)
        self.statements = []
        self.commits = 0
        self.closed = False
        self.rolled_back = False

    def execute(self, stmt):
        self.statements.append(stmt)
        return SimpleNamespace(rowcount=self.rowcounts.pop(0))

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rolled_back = True

    def close(self):
        self.closed = True


def _run(monkeypatch, rowcounts):
    session = _FakeSession(rowcounts)
    monkeypatch.setattr(tasks, "SessionLocal", lambda: session)
    result = tasks.cleanup_expired_refresh_tokens.run()
    return session, result


def test_deletes_in_batches_until_a_short_batch(monkeypatch):
    monkeypatch.setattr(tasks, "REFRESH_TOKEN_CLEANUP_BATCH", 2)
    session, result = _run(monkeypatch, [2, 2, 1])
    assert result["deleted"] == 5
    assert session.commits == 3 and session.closed


def test_keeps_tokens_for_a_day_after_expiry(monkeypatch):
    before = datetime.now(timezone.utc)
    _session, result = _run(monkeypatch, [0])
    cutoff = datetime.fromisoformat(result["cutoff"])
    assert abs((before - timedelta(days=1) - cutoff).total_seconds()) < 5


def test_errors_roll_back_and_close(monkeypatch):
    class Boom(_FakeSession):
        def execute(self, stmt):
            raise RuntimeError("db down")

    session = Boom([])
    monkeypatch.setattr(tasks, "SessionLocal", lambda: session)
    with pytest.raises(RuntimeError):
        tasks.cleanup_expired_refresh_tokens.run()
    assert session.rolled_back and session.closed


def test_delete_statement_targets_only_expired_tokens():
    from sqlalchemy.dialects import postgresql

    cutoff = datetime(2026, 1, 1, tzinfo=timezone.utc)
    sql = str(
        tasks.build_delete_refresh_token_batch(cutoff, 500).compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "DELETE FROM refresh_tokens" in sql
    assert "refresh_tokens.expires_at <" in sql
    assert "2026-01-01" in sql
    assert "LIMIT 500" in sql


def test_scheduled_daily():
    from worker_celery import app

    entry = app.conf.beat_schedule["cleanup-expired-refresh-tokens"]
    assert entry["task"] == "tasks.cleanup_expired_refresh_tokens"
