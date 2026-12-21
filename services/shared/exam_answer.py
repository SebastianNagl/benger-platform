"""The exam answer primitives (core 2.133): the label-config tags of a
written exam answer and the task fields an exam is graded on.

An exam project's label config shows the case text and collects the answer
in four tags, each with an input of its own in the annotation form:
``Angabe`` (the case text, with highlights, comments and the optional
Bearbeitervermerk and Zusatzmaterial sections), ``Notizen`` (the examinee's
notes), ``Gliederung`` (the outline) and ``Loesung`` (the written solution,
the only required field). They are platform field types, so an exam project
validates and its fields are listed without any extension package, and every
tier that builds on exams (generating a grading sheet for one, grading an
answer, the student exam product) uses the same names.

An exam judge grades the examinee's ``loesung`` against the task's
``musterloesung`` (the reference solution in the task data). The names are
bare (no ``human:`` prefix): an annotation field graded against the task.
"""

from __future__ import annotations

from typing import Tuple

#: Label-config tags of a written exam answer; each needs a ``name``.
EXAM_FIELD_TAGS: Tuple[str, ...] = ("Angabe", "Notizen", "Gliederung", "Loesung")

#: The field an exam judge grades: the examinee's written solution.
EXAM_PREDICTION_FIELDS: Tuple[str, ...] = ("loesung",)

#: The field it is graded against: the task's reference solution.
EXAM_REFERENCE_FIELDS: Tuple[str, ...] = ("task.musterloesung",)
