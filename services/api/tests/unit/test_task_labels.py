"""The task title rules and the label a task is shown under (task_labels)."""

from types import SimpleNamespace

import pytest

from task_labels import (
    TASK_TITLE_MAX_LENGTH,
    TaskTitleError,
    import_task_title,
    label_for_task,
    legacy_data_title,
    normalize_task_title,
    task_label,
)


class TestNormalizeTaskTitle:
    @pytest.mark.parametrize(
        "raw, expected",
        [
            (None, None),
            ("", None),
            ("   \n\t ", None),
            ("Klausur 1", "Klausur 1"),
            ("  Klausur\n  Sachenrecht \r\n", "Klausur Sachenrecht"),
            ("§ 823 BGB", "§ 823 BGB"),
        ],
    )
    def test_normalizes(self, raw, expected):
        assert normalize_task_title(raw) == expected

    def test_accepts_the_maximum_length(self):
        title = "x" * TASK_TITLE_MAX_LENGTH
        assert normalize_task_title(title) == title

    def test_rejects_a_longer_title(self):
        with pytest.raises(TaskTitleError):
            normalize_task_title("x" * (TASK_TITLE_MAX_LENGTH + 1))

    def test_truncates_on_request(self):
        title = "a" * (TASK_TITLE_MAX_LENGTH - 1) + " bcd"
        assert normalize_task_title(title, truncate=True) == "a" * (TASK_TITLE_MAX_LENGTH - 1)

    @pytest.mark.parametrize("raw", [42, ["Klausur"], {"de": "Klausur"}, True])
    def test_rejects_non_strings(self, raw):
        with pytest.raises(TaskTitleError):
            normalize_task_title(raw)


class TestImportTaskTitle:
    def test_never_raises(self):
        assert import_task_title(42) is None
        assert import_task_title("x" * 300) == "x" * TASK_TITLE_MAX_LENGTH
        assert import_task_title(" Klausur ") == "Klausur"


class TestLegacyDataTitle:
    def test_reads_title_then_titel(self):
        assert legacy_data_title({"title": "A", "titel": "B"}) == "A"
        assert legacy_data_title({"title": " ", "titel": "B"}) == "B"
        assert legacy_data_title({"titel": "B"}) == "B"

    def test_never_reads_name(self):
        assert legacy_data_title({"name": "Erika Mustermann"}) is None

    @pytest.mark.parametrize("data", [None, [], "title", {"title": 3}])
    def test_ignores_unusable_data(self, data):
        assert legacy_data_title(data) is None


class TestTaskLabel:
    def test_title_wins(self):
        assert task_label("Klausur Sachenrecht", 3, "en") == "Klausur Sachenrecht"

    @pytest.mark.parametrize(
        "language, expected",
        [
            ("de", "Aufgabe 3"),
            ("en", "Task 3"),
            ("fr", "Tâche 3"),
            ("en-GB", "Task 3"),
            ("DE", "Aufgabe 3"),
            (None, "Aufgabe 3"),
            ("es", "Aufgabe 3"),
        ],
    )
    def test_falls_back_to_the_number(self, language, expected):
        assert task_label(None, 3, language) == expected

    def test_blank_title_counts_as_none(self):
        assert task_label("  ", 2, "en") == "Task 2"

    def test_without_a_number(self):
        assert task_label(None, None, "fr") == "Tâche"

    def test_label_for_task_reads_the_row(self):
        assert label_for_task(SimpleNamespace(title=None, inner_id=7), "en") == "Task 7"
        assert label_for_task(SimpleNamespace(title="Klausur", inner_id=7)) == "Klausur"
