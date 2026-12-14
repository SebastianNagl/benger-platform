"""
Unit tests for celery_client.py to increase coverage.
Tests celery app configuration.
"""


class TestCeleryClient:
    def test_import(self):
        """Test that celery_client module can be imported."""
        import celery_client

        assert celery_client is not None

    def test_get_celery_app(self):
        """Test that get_celery_app returns a Celery instance."""
        from celery_client import get_celery_app

        app = get_celery_app()
        assert app is not None
        assert hasattr(app, "send_task")

    def test_celery_app_has_name(self):
        from celery_client import get_celery_app

        app = get_celery_app()
        assert app.main != None  # noqa: E711

    def test_celery_app_config(self):
        from celery_client import get_celery_app

        app = get_celery_app()
        assert hasattr(app, "conf")


class TestSendTaskSafeRetry:
    """send_task_safe retries a failed publish on a fresh app, except a
    timeout: Redis did not answer within the bound, so a fresh app would
    only wait out the same bound again."""

    @staticmethod
    def _failing_app(error):
        from unittest.mock import MagicMock

        app = MagicMock()
        app.send_task.side_effect = error
        return app

    @staticmethod
    def _broker_error(cause):
        from kombu.exceptions import OperationalError

        try:
            try:
                raise cause
            except Exception as exc:
                raise OperationalError(str(exc)) from exc
        except OperationalError as wrapped:
            return wrapped

    def test_timeout_is_raised_without_a_second_publish(self, monkeypatch):
        import pytest
        import redis
        from kombu.exceptions import OperationalError

        import celery_client

        error = self._broker_error(redis.exceptions.TimeoutError("Timeout reading"))
        monkeypatch.setattr(celery_client, "_celery_app", self._failing_app(error))
        recreated = []
        monkeypatch.setattr(
            celery_client, "_create_celery_app", lambda: recreated.append(1)
        )
        with pytest.raises(OperationalError):
            celery_client.send_task_safe("tasks.anything")
        assert recreated == []

    def test_other_failure_is_retried_on_a_fresh_app(self, monkeypatch):
        from unittest.mock import MagicMock

        import redis

        import celery_client

        error = self._broker_error(redis.exceptions.ConnectionError("reset"))
        monkeypatch.setattr(celery_client, "_celery_app", self._failing_app(error))
        fresh = MagicMock()
        fresh.send_task.return_value = "sent"
        monkeypatch.setattr(celery_client, "_create_celery_app", lambda: fresh)
        assert celery_client.send_task_safe("tasks.anything") == "sent"
        fresh.send_task.assert_called_once_with("tasks.anything")
