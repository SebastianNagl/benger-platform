"""Penalties on a grading sheet: lines that deduct points and/or fail the exam.

A grading sheet (``task_rubrics`` row) may carry, beside its outline, an
optional list of penalty lines in its own column ``task_rubrics.penalties``.
A line names a mistake (``text``) and what applying it does: it deducts
``points`` from the sheet total, and/or it is a cardinal error
(``knockout``), which deducts as many points as it takes to fail the exam.
Penalties are off by default (``NULL``), every
line is the examiner's choice, and no list of mistakes is built in: which
errors justify a deduction or a failed exam is not settled in the literature,
so the platform only provides the mechanism.

The document::

    {
      "version": 1,
      "lines": [
        {
          "key": "p1",              # stable id; gradings name the line by it
          "text": "...",            # the mistake
          "points": 5,              # BE deducted (0 or more, half points)
          "mode": "fixed",          # "fixed": exactly ``points``;
                                    # "up_to": the grader picks 0..points
          "knockout": false,        # true: a cardinal error, the exam
                                    # is not passed
          "boundary": "...",        # optional: where the line does NOT apply
          "hints": ["..."]          # optional: how to recognise the mistake
        }
      ]
    }

A line deducts points or is a cardinal error or both; a line that does
neither is refused. Keys are kept across edits (a line without one gets the next free
``p<n>``), because a grading records the key of every line it applied.

Applying penalties (:func:`apply_penalties`) takes the grader's decision
per line (applied or not, the points of an ``up_to`` line, and a reason,
which every applied line needs: a deduction is a grading decision the
candidate is owed the reason for). :func:`grade_with_penalties` then computes
the grading: the step points (gross), minus the applied points, and for an
applied cardinal error minus exactly as many further points as bring the
score to the highest score the sheet's Notenschlüssel grades one below the
pass grade (3 of 18 on the standard key; nothing when the score is already
there, never below 0). That amount is computed from the key at grading time
and again whenever the key changes (:func:`regrade_with_penalties`), and it
is recorded and shown as a deduction in points like every other line. The
net points (floored at 0) are stored as ``details.total_score``, so every
reader of the total keeps reading the number the grade was computed from;
an answer with a cardinal error never passes.

This module is never imported by ``rubric_structure`` or the judge modules
(``ml_evaluation``): the AI judge does not see or apply penalties, people
do. It may import ``rubric_structure``; nothing it does changes how a sheet
without penalties grades.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional

from rubric_structure import (
    effective_grade_scale,
    format_points,
    grade_for_rubric,
    resolve_grade_scale,
)

PENALTIES_VERSION = 1
PENALTY_MODES = ("fixed", "up_to")
DEFAULT_PENALTY_MODE = "fixed"
PENALTY_SOURCES = ("human", "ai")
DEFAULT_PENALTY_SOURCE = "human"

MAX_PENALTY_LINES = 50
MAX_PENALTY_POINTS = 1000
MAX_PENALTY_TEXT_LEN = 500
MAX_PENALTY_BOUNDARY_LEN = 1000
MAX_PENALTY_HINTS = 20
MAX_PENALTY_HINT_LEN = 1000
MAX_PENALTY_REASON_LEN = 2000
MAX_PENALTY_EVIDENCE_LEN = 2000

PENALTY_KEY_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_GENERATED_KEY = re.compile(r"^p(\d+)$")

_DOCUMENT_FIELDS = {"version", "lines"}
_LINE_FIELDS = {"key", "text", "points", "mode", "knockout", "boundary", "hints"}
_DECISION_FIELDS = {"applied", "points", "reason", "evidence", "source"}


class PenaltyApplicationError(ValueError):
    """A grader's penalty decisions do not fit the sheet's penalty lines.

    ``errors`` lists the violations; ``str(exc)`` joins them.
    """

    def __init__(self, errors: List[str]):
        self.errors = list(errors)
        super().__init__(self.errors)

    def __str__(self) -> str:
        return "; ".join(self.errors)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_points(value: Any) -> bool:
    """A finite number of at least 0 on the half-point grid."""
    if not _is_number(value):
        return False
    number = float(value)
    return (
        math.isfinite(number)
        and number >= 0
        and abs(number * 2 - round(number * 2)) < 1e-9
    )


def _points(value: Any) -> Any:
    """Half-point number as ``int`` when integral, else ``float``."""
    number = float(value)
    return int(number) if number.is_integer() else number


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _lines(document: Any) -> List[Any]:
    if not isinstance(document, dict):
        return []
    lines = document.get("lines")
    return lines if isinstance(lines, list) else []


# ---------------------------------------------------------------------------
# The penalty lines of a sheet
# ---------------------------------------------------------------------------


def validate_penalties(document: Any) -> List[str]:
    """Contract violations of a sheet's penalty document (``[]`` when valid).

    ``None`` (no penalties) is valid. Unknown fields are refused rather than
    dropped, so a client never believes it stored something the sheet does
    not keep.
    """
    if document is None:
        return []
    if not isinstance(document, dict):
        return ["penalties must be an object with a list of lines"]
    errors: List[str] = []
    unknown = sorted(set(document) - _DOCUMENT_FIELDS)
    if unknown:
        errors.append(f"penalties: unknown field(s) {', '.join(unknown)}")
    version = document.get("version", PENALTIES_VERSION)
    if version != PENALTIES_VERSION:
        errors.append(f"penalties: version must be {PENALTIES_VERSION}")
    lines = document.get("lines")
    if lines is None:
        lines = []
    if not isinstance(lines, list):
        return errors + ["penalties: lines must be a list"]
    if len(lines) > MAX_PENALTY_LINES:
        errors.append(f"penalties: at most {MAX_PENALTY_LINES} lines, got {len(lines)}")
    seen: Dict[str, int] = {}
    for index, line in enumerate(lines, start=1):
        where = f"penalty line {index}"
        if not isinstance(line, dict):
            errors.append(f"{where}: must be an object")
            continue
        unknown = sorted(set(line) - _LINE_FIELDS)
        if unknown:
            errors.append(f"{where}: unknown field(s) {', '.join(unknown)}")
        key = line.get("key")
        if key is not None:
            if not isinstance(key, str) or not PENALTY_KEY_PATTERN.match(key):
                errors.append(
                    f"{where}: key must be 1 to 40 lower-case letters, digits, '_' or '-'"
                )
            elif key in seen:
                errors.append(
                    f"{where}: key {key!r} is already used by line {seen[key]}"
                )
            else:
                seen[key] = index
        text = _text(line.get("text"))
        if not text:
            errors.append(f"{where}: text is required")
        elif len(text) > MAX_PENALTY_TEXT_LEN:
            errors.append(
                f"{where}: text is longer than {MAX_PENALTY_TEXT_LEN} characters"
            )
        points = line.get("points", 0)
        points_ok = _is_points(points) and float(points) <= MAX_PENALTY_POINTS
        if not points_ok:
            errors.append(
                f"{where}: points must be 0 to {MAX_PENALTY_POINTS} in half points"
            )
        mode = line.get("mode", DEFAULT_PENALTY_MODE)
        if mode not in PENALTY_MODES:
            errors.append(f"{where}: mode must be one of {', '.join(PENALTY_MODES)}")
        knockout = line.get("knockout", False)
        if not isinstance(knockout, bool):
            errors.append(f"{where}: knockout must be true or false")
        if points_ok and isinstance(knockout, bool) and float(points) == 0:
            if mode == "up_to":
                errors.append(
                    f"{where}: a line deducting up to some points needs points above 0"
                )
            elif not knockout:
                errors.append(
                    f"{where}: a line must deduct points or be a cardinal error, or both"
                )
        boundary = line.get("boundary")
        if boundary is not None:
            if not isinstance(boundary, str):
                errors.append(f"{where}: boundary must be text")
            elif len(boundary.strip()) > MAX_PENALTY_BOUNDARY_LEN:
                errors.append(
                    f"{where}: boundary is longer than {MAX_PENALTY_BOUNDARY_LEN} characters"
                )
        hints = line.get("hints")
        if hints is not None:
            if not isinstance(hints, list) or not all(
                isinstance(h, str) for h in hints
            ):
                errors.append(f"{where}: hints must be a list of texts")
            elif len(hints) > MAX_PENALTY_HINTS:
                errors.append(f"{where}: at most {MAX_PENALTY_HINTS} hints")
            elif any(len(h.strip()) > MAX_PENALTY_HINT_LEN for h in hints):
                errors.append(
                    f"{where}: a hint is longer than {MAX_PENALTY_HINT_LEN} characters"
                )
    return errors


def normalize_penalties(document: Any) -> Optional[Dict[str, Any]]:
    """The stored form of a VALID penalty document (run
    :func:`validate_penalties` first), or ``None`` when it has no lines.

    Every line gets all fields with their defaults, trimmed texts and no
    empty hints; a line without a key gets the next free ``p<n>`` (after
    the highest ``p<n>`` in use, so a removed line's key is not handed to
    a new line).
    """
    lines = [line for line in _lines(document) if isinstance(line, dict)]
    if not lines:
        return None
    used = {line["key"] for line in lines if isinstance(line.get("key"), str)}
    next_number = 1 + max(
        (int(m.group(1)) for m in (_GENERATED_KEY.match(k) for k in used) if m),
        default=0,
    )
    out: List[Dict[str, Any]] = []
    for line in lines:
        key = line.get("key")
        if not isinstance(key, str):
            while f"p{next_number}" in used:
                next_number += 1
            key = f"p{next_number}"
            used.add(key)
            next_number += 1
        boundary = _text(line.get("boundary")) or None
        out.append(
            {
                "key": key,
                "text": _text(line.get("text")),
                "points": _points(line.get("points", 0)),
                "mode": line.get("mode", DEFAULT_PENALTY_MODE),
                "knockout": bool(line.get("knockout", False)),
                "boundary": boundary,
                "hints": [h.strip() for h in line.get("hints") or [] if h.strip()],
            }
        )
    return {"version": PENALTIES_VERSION, "lines": out}


def penalty_lines(document: Any) -> List[Dict[str, Any]]:
    """The lines of a stored penalty document (``[]`` for ``None``)."""
    return [line for line in _lines(document) if isinstance(line, dict)]


def has_penalties(document: Any) -> bool:
    """Whether a sheet carries at least one penalty line."""
    return bool(penalty_lines(document))


def has_knockout(document: Any) -> bool:
    """Whether any penalty line of a sheet is a knockout."""
    return any(line.get("knockout") is True for line in penalty_lines(document))


def penalties_equal(a: Any, b: Any) -> bool:
    """Content equality of two penalty documents after normalization.

    ``None`` and a document without lines are equal; the keys count, since
    gradings name lines by them.
    """
    return normalize_penalties(a) == normalize_penalties(b)


def penalties_without_guidance(document: Any) -> Any:
    """A copy without each line's recognition hints and boundary text.

    What a participant may see of a sheet whose guidance is withheld
    (``rubric_structure.structure_without_guidance``): which mistakes are
    penalised and what they cost, not how a grader recognises them.
    Non-dict input is returned untouched.
    """
    if not isinstance(document, dict):
        return document
    return {
        **document,
        "lines": [
            {**line, "boundary": None, "hints": []} for line in penalty_lines(document)
        ],
    }


def total_penalty_points(document: Any) -> Any:
    """The most a sheet's penalty lines can deduct together (their points)."""
    return _points(
        sum(float(line.get("points") or 0) for line in penalty_lines(document))
    )


# ---------------------------------------------------------------------------
# Applying penalties to one answer
# ---------------------------------------------------------------------------


@dataclass
class PenaltyOutcome:
    """What a grader's penalty decisions amount to for one answer.

    ``lines`` holds one entry per penalty line of the sheet, applied or not,
    in the sheet's order: ``{key, text, mode, max_points, knockout,
    applied, points, knockout_points, reason, evidence, source}``,
    ``points`` being what the line deducts (0 when not applied) and
    ``knockout`` whether the line is a cardinal error (it fails the answer
    only when applied). ``penalty_points`` adds up the lines' own points;
    the amount a cardinal error deducts on top depends on the key and is
    added by :func:`grade_with_penalties` (``knockout_points``).
    """

    penalty_points: Any = 0
    knockout: bool = False
    lines: List[Dict[str, Any]] = field(default_factory=list)


def apply_penalties(document: Any, decisions: Any) -> PenaltyOutcome:
    """Check a grader's ``decisions`` against the sheet's penalty lines.

    ``decisions`` maps a line key to ``{"applied": bool, "points": number,
    "reason": text, "evidence": text, "source": "human" | "ai"}``; a line
    without a decision is not applied. Rules:

    - every key names a line of the sheet, and ``applied`` is true or false;
    - an applied line needs a reason;
    - a ``fixed`` line deducts exactly its points (``points`` may be omitted;
      any other value is refused);
    - an ``up_to`` line needs ``points`` from 0 to its points, in half points.

    Raises :class:`PenaltyApplicationError` listing every violation.
    ``None`` or an empty mapping applies nothing.
    """
    if decisions is None:
        decisions = {}
    if not isinstance(decisions, Mapping):
        raise PenaltyApplicationError(
            ["penalty decisions must map line keys to decisions"]
        )
    lines = penalty_lines(document)
    by_key = {line.get("key"): line for line in lines}
    errors: List[str] = []
    for key in decisions:
        if key not in by_key:
            errors.append(f"penalty {key!r}: the sheet has no such line")

    outcome_lines: List[Dict[str, Any]] = []
    deducted_total = 0.0
    knockout = False
    for line in lines:
        key = line.get("key")
        decision = decisions.get(key)
        where = f"penalty {key!r}"
        applied = False
        deducted = 0.0
        reason: Optional[str] = None
        evidence: Optional[str] = None
        source = DEFAULT_PENALTY_SOURCE
        if decision is not None:
            if not isinstance(decision, Mapping):
                errors.append(f"{where}: the decision must be an object")
                decision = {}
            unknown = sorted(set(decision) - _DECISION_FIELDS)
            if unknown:
                errors.append(f"{where}: unknown field(s) {', '.join(unknown)}")
            applied_value = decision.get("applied", False)
            if not isinstance(applied_value, bool):
                errors.append(f"{where}: applied must be true or false")
            applied = applied_value is True
            raw_reason = decision.get("reason")
            if raw_reason is not None and not isinstance(raw_reason, str):
                errors.append(f"{where}: reason must be text")
            reason = _text(raw_reason) if isinstance(raw_reason, str) else ""
            if len(reason) > MAX_PENALTY_REASON_LEN:
                errors.append(
                    f"{where}: reason is longer than {MAX_PENALTY_REASON_LEN} characters"
                )
            reason = reason or None
            raw_evidence = decision.get("evidence")
            if raw_evidence is not None and not isinstance(raw_evidence, str):
                errors.append(f"{where}: evidence must be text")
            evidence = _text(raw_evidence) if isinstance(raw_evidence, str) else ""
            if len(evidence) > MAX_PENALTY_EVIDENCE_LEN:
                errors.append(
                    f"{where}: evidence is longer than {MAX_PENALTY_EVIDENCE_LEN} characters"
                )
            evidence = evidence or None
            source = decision.get("source", DEFAULT_PENALTY_SOURCE)
            if source not in PENALTY_SOURCES:
                errors.append(
                    f"{where}: source must be one of {', '.join(PENALTY_SOURCES)}"
                )
                source = DEFAULT_PENALTY_SOURCE
            if applied:
                if reason is None:
                    errors.append(f"{where}: an applied penalty needs a reason")
                deducted = _decided_points(where, line, decision.get("points"), errors)
        max_points = float(line.get("points") or 0)
        if applied:
            deducted_total += deducted
            knockout = knockout or line.get("knockout") is True
        outcome_lines.append(
            {
                "key": key,
                "text": line.get("text"),
                "mode": line.get("mode", DEFAULT_PENALTY_MODE),
                "max_points": _points(max_points),
                "knockout": line.get("knockout") is True,
                "applied": applied,
                "points": _points(deducted),
                "knockout_points": 0,
                "reason": reason,
                "evidence": evidence,
                "source": source,
            }
        )
    if errors:
        raise PenaltyApplicationError(errors)
    return PenaltyOutcome(
        penalty_points=_points(deducted_total), knockout=knockout, lines=outcome_lines
    )


def _decided_points(
    where: str, line: Dict[str, Any], value: Any, errors: List[str]
) -> float:
    """The points an applied line deducts, per its mode (errors appended)."""
    line_points = float(line.get("points") or 0)
    if line.get("mode", DEFAULT_PENALTY_MODE) == "up_to":
        if value is None:
            errors.append(
                f"{where}: say how many points to deduct (0 to {format_points(line_points)})"
            )
            return 0.0
        if not _is_points(value) or float(value) > line_points:
            errors.append(
                f"{where}: points must be 0 to {format_points(line_points)} in half points"
            )
            return 0.0
        return float(value)
    if value is not None and (not _is_number(value) or float(value) != line_points):
        errors.append(
            f"{where}: this line deducts exactly {format_points(line_points)} points"
        )
    return line_points


# ---------------------------------------------------------------------------
# The grade
# ---------------------------------------------------------------------------


def knockout_grade_cap(pass_grade: Any) -> int:
    """The highest grade an answer with a cardinal error can get: one below
    the pass grade (3 of 18 on the standard key), never below 0."""
    try:
        return max(0, int(pass_grade) - 1)
    except (TypeError, ValueError):
        return 0


def _pass_grade(rubric: Any, fallback_total: Any, project_config: Any) -> int:
    """The pass grade of the Notenschlüssel that grades ``rubric`` (the same
    key and total ``rubric_structure.grade_for_rubric`` uses)."""
    total = getattr(rubric, "total_points", None)
    if not _is_number(total) or float(total) <= 0:
        total = fallback_total
    scale = resolve_grade_scale(project_config, rubric)
    return int(effective_grade_scale(scale, total)["pass_grade"])


def _finite_points(value: Any) -> float:
    """A finite number of points of at least 0 (anything else counts as 0)."""
    number = float(value) if _is_number(value) else 0.0
    return max(0.0, number) if math.isfinite(number) else 0.0


def knockout_deduction(
    rubric: Any, points: Any, fallback_total: Any, project_config: Any = None
) -> Any:
    """The BE a cardinal error (an applied ``knockout`` line) deducts from
    ``points``, the net points after every other deduction.

    Exactly as many BE as bring the score down to the highest score, in half
    points, whose grade on the key that grades ``rubric`` is at most one
    below the pass grade (:func:`knockout_grade_cap`): 0 when ``points``
    already grade there, never more than ``points`` (the score never goes
    below 0). The amount follows from the key, so it is computed again
    whenever the points, the other deductions or the key change.
    """
    value = _finite_points(points)
    cap = knockout_grade_cap(_pass_grade(rubric, fallback_total, project_config))

    def grade(score: float) -> int:
        return grade_for_rubric(rubric, score, fallback_total, project_config)[0]

    if grade(value) <= cap:
        return 0
    if grade(0.0) > cap:
        return _points(value)
    # The highest half-point step k / 2 below ``value`` that grades at most
    # ``cap``; the grade only rises with the score, so a binary search finds it.
    low, high = 0, math.ceil(value * 2) - 1
    while low < high:
        middle = (low + high + 1) // 2
        if grade(middle / 2) <= cap:
            low = middle
        else:
            high = middle - 1
    return _points(round(value - low / 2, 6))


def grade_with_penalties(
    rubric: Any,
    gross_points: Any,
    fallback_total: Any,
    project_config: Any = None,
    outcome: Optional[PenaltyOutcome] = None,
) -> Dict[str, Any]:
    """The grading fields of one answer graded on ``rubric`` with penalties.

    ``gross_points`` is the sum of the step points; ``outcome`` what
    :func:`apply_penalties` made of the grader's decisions (``None``: no
    penalty applied). The applied lines' points are deducted first; when an
    applied line is a cardinal error (``knockout``), it then also deducts
    :func:`knockout_deduction` of what is left, so the cardinal error shows
    as a deduction in points like every other line. Returns the keys a
    writer stores in the grading's ``details``::

        gross_score      the step points
        penalty_points   every deduction together, the cardinal error's
                         computed amount included
        knockout_points  the cardinal error's computed amount (0 without one)
        total_score      max(0, gross_score - penalty_points)
        knockout         whether an applied line is a cardinal error
        grade_points     the grade from total_score
        passed           grade_points reaches the pass grade, never with a
                         cardinal error
        grade_scale_source
        penalties        the outcome's lines; the first applied cardinal
                         error line carries the computed amount in
                         ``knockout_points`` and in its ``points``

    ``total_score`` is the net points, so the readers of a grading's total
    (exports, the LMS) keep reading the number the grade was computed from;
    ``gross_score`` keeps the step points apart for anyone measuring the
    steps alone.
    """
    if outcome is None:
        outcome = PenaltyOutcome()
    gross = _finite_points(gross_points)
    deducted = _finite_points(outcome.penalty_points)
    net = max(0.0, gross - deducted)
    lines = [dict(line) for line in outcome.lines]
    knockout_points = 0.0
    if outcome.knockout:
        knockout_points = float(
            knockout_deduction(rubric, net, fallback_total, project_config)
        )
        net = max(0.0, net - knockout_points)
        for line in lines:
            if line.get("applied") and line.get("knockout"):
                line["knockout_points"] = _points(knockout_points)
                line["points"] = _points(
                    float(line.get("points") or 0) + knockout_points
                )
                break
    grade, passed, source = grade_for_rubric(
        rubric, net, fallback_total, project_config
    )
    if outcome.knockout:
        # The deduction already brought the grade below the pass grade; a key
        # whose pass grade is 0 (every grade passes) still fails the answer.
        cap = knockout_grade_cap(_pass_grade(rubric, fallback_total, project_config))
        grade, passed = min(grade, cap), False
    return {
        "gross_score": _points(gross),
        "penalty_points": _points(deducted + knockout_points),
        "knockout_points": _points(knockout_points),
        "total_score": _points(net),
        "knockout": bool(outcome.knockout),
        "grade_points": grade,
        "passed": passed,
        "grade_scale_source": source,
        "penalties": lines,
    }


def regrade_with_penalties(
    rubric: Any,
    details: Mapping[str, Any],
    fallback_total: Any,
    project_config: Any = None,
) -> Dict[str, Any]:
    """:func:`grade_with_penalties` again for a stored grading's ``details``,
    under the key that grades ``rubric`` now.

    What the grader decided stays: the step points (``gross_score``), the
    lines they applied and the points those lines deduct. What follows from
    the key is computed again: the cardinal error's amount, the net points
    and the grade, exactly as a fresh grading would compute them. A grading
    stored without ``gross_score`` counts its net points plus its
    deductions as the step points.
    """
    stored_lines = [
        dict(line)
        for line in details.get("penalties") or []
        if isinstance(line, Mapping)
    ]
    lines_knockout_points = sum(
        _finite_points(line.get("knockout_points")) for line in stored_lines
    )
    stored_knockout_points = (
        _finite_points(details.get("knockout_points"))
        if _is_number(details.get("knockout_points"))
        else lines_knockout_points
    )
    other = max(
        0.0, _finite_points(details.get("penalty_points")) - stored_knockout_points
    )
    gross = details.get("gross_score")
    if not _is_number(gross):
        gross = (
            _finite_points(details.get("total_score")) + other + stored_knockout_points
        )
    for line in stored_lines:
        computed = _finite_points(line.get("knockout_points"))
        if computed:
            line["points"] = _points(
                max(0.0, _finite_points(line.get("points")) - computed)
            )
        if "knockout_points" in line:
            line["knockout_points"] = 0
    outcome = PenaltyOutcome(
        penalty_points=_points(other),
        knockout=details.get("knockout") is True,
        lines=stored_lines,
    )
    return grade_with_penalties(rubric, gross, fallback_total, project_config, outcome)
