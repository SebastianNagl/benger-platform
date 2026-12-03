"""The grader's email when Korrektur items are assigned to them.

The sender writes the title and message; the template adds the project, the
count, the priority as its German label, the due date as "dd.mm.yyyy, HH:MM"
and who assigned, and never the raw data: metric id, target type and id, ISO
due date.
"""

import asyncio
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from email_templates.template_map import template_for
from mailer.branding import resolve_email_brand
from models import NotificationType

TYPE = NotificationType.KORREKTUR_ASSIGNED


@pytest.fixture
def email_svc():
    with patch("mailer.email_service.SendGridClient") as mock_sg:
        with patch("database.SessionLocal"):
            from email_service import EmailService

            svc = EmailService()
            svc.mail_client = mock_sg.return_value
            svc.mail_client.send_message.return_value = {"status": "success"}
            svc.mail_enabled = True
            return svc


def _send(email_svc, data):
    notification = SimpleNamespace(
        type=TYPE.value,
        title="Korrektur zugewiesen: Klausur 1",
        message="Dir wurde eine Abgabe zur Korrektur zugewiesen.",
        data=data,
    )
    ok = asyncio.run(
        email_svc.send_notification_email(
            "grader@example.com", notification, brand=resolve_email_brand(None)
        )
    )
    assert ok is True
    return email_svc.mail_client.send_message.call_args.kwargs


def test_own_template():
    assert template_for(TYPE) == "korrektur_assigned.html"
    assert template_for(TYPE.value) == "korrektur_assigned.html"


def test_renders_the_senders_text_without_raw_data(email_svc):
    kwargs = _send(
        email_svc,
        {
            "project_id": "p1",
            "project_title": "Klausur 1",
            "metric": "korrektur_falloesung",
            "target_type": "annotation",
            "target_id": "0f5c2b1e-aaaa-bbbb-cccc-000000000000",
            "count": 1,
            "assigned_by": "Kim Lehrkraft",
            "priority": 3,
            "due_date": "2026-12-04T18:00:00",
        },
    )
    assert kwargs["subject"] == "Korrektur zugewiesen: Klausur 1"
    html = kwargs["html_body"]
    assert "Dir wurde eine Abgabe zur Korrektur zugewiesen." in html
    assert "Projekt: <strong>Klausur 1</strong>" in html
    assert "Abgaben: 1" in html
    assert "Priorität: Hoch" in html
    assert "Fällig: 04.12.2026, 18:00" in html
    assert "Zugewiesen von: Kim Lehrkraft" in html
    for raw in (
        "korrektur_falloesung",
        "annotation",
        "0f5c2b1e",
        "2026-12-04T18:00:00",
    ):
        assert raw not in html
    assert 'lang="de"' in html
    assert "/settings/notifications" in html


def test_renders_without_data(email_svc):
    html = _send(email_svc, None)["html_body"]
    for line in ("Projekt:", "Abgaben:", "Priorität:", "Fällig:", "Zugewiesen von:"):
        assert line not in html
    assert "Dir wurde eine Abgabe zur Korrektur zugewiesen." in html


@pytest.mark.parametrize(
    "due_date, shown",
    [
        ("2026-12-10T18:00", "10.12.2026, 18:00"),
        ("2026-12-10T18:00:59.123456", "10.12.2026, 18:00"),
        ("2026-12-10T18:00:00+02:00", "10.12.2026, 18:00"),
        ("2026-12-10T18:00:00Z", "10.12.2026, 18:00"),
        ("2026-01-02T07:05:00-05:00", "02.01.2026, 07:05"),
    ],
)
def test_due_date_in_german_wall_time(email_svc, due_date, shown):
    html = _send(email_svc, {"due_date": due_date})["html_body"]
    assert f"Fällig: {shown}" in html
    assert due_date not in html


@pytest.mark.parametrize(
    "due_date", ["nächste Woche", "2026-13-40T99:99", "12/10/2026"]
)
def test_unparseable_due_date_is_left_out(email_svc, due_date):
    html = _send(email_svc, {"due_date": due_date, "count": 2})["html_body"]
    assert "Fällig:" not in html
    assert due_date not in html
    assert "Abgaben: 2" in html


@pytest.mark.parametrize(
    "priority, shown",
    [(1, "Niedrig"), (2, "Mittel"), (3, "Hoch"), (4, "Dringend"), (7, "7")],
)
def test_priority_label(email_svc, priority, shown):
    html = _send(email_svc, {"priority": priority})["html_body"]
    assert f"Priorität: {shown}<" in html


def test_zero_priority_is_left_out(email_svc):
    html = _send(email_svc, {"priority": 0, "count": 3})["html_body"]
    assert "Priorität:" not in html
    assert "Abgaben: 3" in html
