"""Stored notification texts in the recipient's language.

A notification row's title and message are what the emails show and what
the web app falls back to. They come from ``shared/notification_texts.json``
(German by default, the language ``mail_language_for`` picks), filled from
the notification's data; the caller's own text stays where the catalog
cannot render it.
"""

from unittest.mock import MagicMock, patch

import pytest

from models import NotificationType
from notification_service import NotificationService
from notification_texts import FREE_TEXT_TYPES, TEXTS, localized_notification


class TestLocalizedNotification:
    @pytest.mark.parametrize(
        "language,title,message",
        [
            ("de", "Projekt gelöscht: Akte A", "Ann hat das Projekt 'Akte A' gelöscht"),
            ("en", "Project Deleted: Akte A", "Ann has deleted project 'Akte A'"),
            (
                "fr",
                "Projet supprimé : Akte A",
                "Ann a supprimé le projet « Akte A »",
            ),
        ],
    )
    def test_each_language(self, language, title, message):
        data = {"project_title": "Akte A", "deleted_by_username": "Ann"}
        assert localized_notification("project_deleted", data, language) == (title, message)

    def test_unknown_language_falls_back_to_german(self):
        data = {"project_title": "Akte A", "deleted_by_username": "Ann"}
        assert localized_notification("project_deleted", data, "es")[0] == (
            "Projekt gelöscht: Akte A"
        )
        assert localized_notification("project_deleted", data, None)[0] == (
            "Projekt gelöscht: Akte A"
        )

    def test_aliases_the_frontend_also_reads(self):
        data = {"project_title": "Akte A", "deleted_by": "Ann"}
        assert localized_notification("project_deleted", data, "de")[1] == (
            "Ann hat das Projekt 'Akte A' gelöscht"
        )

    @pytest.mark.parametrize(
        "data",
        [
            {"project_title": "Akte A"},
            {"project_title": "Akte A", "deleted_by_username": None},
            {"project_title": "", "deleted_by_username": "Ann"},
        ],
    )
    def test_a_placeholder_the_data_cannot_fill_keeps_the_callers_text(self, data):
        assert localized_notification("project_deleted", data, "de") is None

    @pytest.mark.parametrize(
        "language,title",
        [
            ("de", "Evaluierung abgeschlossen"),
            ("en", "Evaluation completed"),
            ("fr", "Évaluation terminée"),
        ],
    )
    def test_fallback_title_when_the_data_has_no_project_title(self, language, title):
        data = {"samples_evaluated": 1, "samples_errored": 0, "pass_rate": 1.0}
        assert localized_notification("evaluation_completed", data, language)[0] == title

    def test_the_full_title_wins_over_the_fallback(self):
        data = {"project_title": "Akte A", "samples_evaluated": 1}
        assert localized_notification("evaluation_completed", data, "de") == (
            "Evaluierung abgeschlossen: Akte A",
            "1 Antworten evaluiert.",
        )

    @pytest.mark.parametrize("notification_type", sorted(FREE_TEXT_TYPES))
    def test_free_text_types_keep_the_callers_text(self, notification_type):
        assert localized_notification(notification_type, {"alert_type": "x"}, "de") is None

    def test_korrektur_assignment_with_notes_and_due_date(self):
        data = {
            "project_title": "Akte A",
            "assigned_by": "Ann",
            "count": 2,
            "priority": 0,
            "due_on": "2026-12-24",
            "notes": "Bitte zuerst Aufgabe 1",
        }
        assert localized_notification("korrektur_assigned", data, "de") == (
            "Korrektur zugewiesen: Akte A",
            "Ann hat dir 2 Korrekturelement(e) im Projekt 'Akte A' zugewiesen."
            " Fällig am 2026-12-24.\nHinweis: Bitte zuerst Aufgabe 1",
        )

    def test_unknown_type_keeps_the_callers_text(self):
        assert localized_notification("no_such_type", {}, "de") is None

    def test_text_key_picks_another_entry(self):
        data = {
            "text_key": "member_added_to_group",
            "organization_name": "TUM",
            "group_name": "Tutoren",
            "group_role": "member",
            "added_by_name": "Ann",
        }
        assert localized_notification("member_joined", data, "de") == (
            "Zur Gruppe Tutoren hinzugefügt",
            "Ann hat dich in TUM der Gruppe Tutoren hinzugefügt (Rolle: member).",
        )

    def test_extras_append_only_the_sentences_whose_data_is_set(self):
        base = {"project_title": "Akte A", "assigned_by": "Ann", "task_count": 2}
        assert localized_notification("task_assigned", {**base, "priority": 0}, "de")[1] == (
            "Ann hat dir 2 Aufgabe(n) im Projekt 'Akte A' zugewiesen."
        )
        full = {**base, "priority": 3, "due_on": "2026-12-24", "notes": "Bitte bis Freitag"}
        assert localized_notification("task_assigned", full, "en")[1] == (
            "Ann assigned you 2 task(s) in project 'Akte A'. Priority: 3."
            " Due: 2026-12-24.\nNotes: Bitte bis Freitag"
        )

    def test_every_entry_has_the_same_placeholders_in_each_language(self):
        import re

        def names(texts):
            parts = [texts["title"], texts["message"], texts.get("fallbackTitle", "")]
            parts += [sentence for _, sentence in texts.get("extras", [])]
            return set(re.findall(r"\{(\w+)\}", "".join(parts)))

        for key, entry in TEXTS.items():
            assert set(entry) == {"de", "en", "fr"}, key
            assert names(entry["de"]) == names(entry["en"]) == names(entry["fr"]), key
            if "fallbackTitle" in entry["de"]:
                assert all("fallbackTitle" in entry[lang] for lang in ("en", "fr")), key


class TestStoredText:
    @patch("mailer.notification_service.get_celery_app")
    @patch("mailer.notification_service.NotificationService._user_wants_channel", return_value=True)
    def _create(self, data, _wants, _celery, title="Project Deleted: Akte A"):
        db = MagicMock()
        return NotificationService.create_notification(
            db=db,
            user_ids=["user-1"],
            notification_type=NotificationType.PROJECT_DELETED,
            title=title,
            message="Ann has deleted project 'Akte A'",
            data=data,
        )

    def test_the_row_carries_the_german_text_by_default(self):
        (row,) = self._create({"project_title": "Akte A", "deleted_by_username": "Ann"})
        assert row.title == "Projekt gelöscht: Akte A"
        assert row.message == "Ann hat das Projekt 'Akte A' gelöscht"

    def test_the_callers_text_stays_when_the_data_cannot_fill_the_catalog(self):
        (row,) = self._create({"project_title": "Akte A"})
        assert row.title == "Project Deleted: Akte A"
        assert row.message == "Ann has deleted project 'Akte A'"
