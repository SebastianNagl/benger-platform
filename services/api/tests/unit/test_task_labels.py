"""The task title rules (task_labels): how a title is stored, and how
readers show it (core 2.133)."""

from types import SimpleNamespace

import pytest

from task_labels import (
    TASK_TITLE_MAX_LENGTH,
    TaskTitleError,
    clean_title,
    import_task_title,
    legacy_task_title,
    normalize_task_title,
    numbered_task_label,
    task_title,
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


# --------------------------------------------------------------------------- #
# Readers (core 2.133)
# --------------------------------------------------------------------------- #
class TestCleanTitle:
    def test_folds_whitespace_onto_one_line(self):
        assert clean_title("  BGB\n\tAT  ") == "BGB AT"
        assert clean_title("BGB AT") == "BGB AT"

    def test_cuts_to_the_column_width(self):
        assert clean_title("x" * 250) == "x" * 200
        assert clean_title("a" * 199 + " b") == "a" * 199

    def test_blank_and_non_text_are_none(self):
        for value in (None, "", "   ", 7, ["BGB"], {"title": "BGB"}):
            assert clean_title(value) is None


class TestTaskTitle:
    def test_reads_the_column(self):
        assert task_title(SimpleNamespace(title=" Klausur 2 ")) == "Klausur 2"

    def test_never_reads_the_task_data(self):
        assert task_title(SimpleNamespace(title=None, data={"title": "From data"})) is None
        assert task_title(SimpleNamespace(data={"title": "x"})) is None


class TestLegacyTaskTitle:
    def test_the_column_wins(self):
        assert legacy_task_title("BGB AT", {"title": "Old"}) == "BGB AT"

    def test_falls_back_to_title_then_titel(self):
        assert legacy_task_title(None, {"title": "Case 1", "titel": "Case A"}) == "Case 1"
        assert legacy_task_title("  ", {"titel": " Case  A "}) == "Case A"

    def test_never_reads_name(self):
        assert legacy_task_title(None, {"name": "Erika Mustermann"}) is None

    def test_data_that_is_not_an_object(self):
        assert legacy_task_title(None, ["title"]) is None
        assert legacy_task_title(None, None) is None


class TestNumberedLabel:
    def test_number_and_title(self):
        assert numbered_task_label("Aufgabe 3", "BGB AT") == "Aufgabe 3: BGB AT"
        assert numbered_task_label("Aufgabe 3", "BGB AT", " ") == "Aufgabe 3 BGB AT"

    def test_the_number_alone_without_a_title(self):
        assert numbered_task_label("Aufgabe 3", None) == "Aufgabe 3"
        assert numbered_task_label("Aufgabe 3", " ") == "Aufgabe 3"
