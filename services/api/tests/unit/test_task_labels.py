"""The task title rules (task_labels)."""

import pytest

from task_labels import (
    TASK_TITLE_MAX_LENGTH,
    TaskTitleError,
    import_task_title,
    normalize_task_title,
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
