"""Bewertungsbogen structure: the canonical hierarchical rubric contract.

A per-task grading rubric (``task_rubrics`` row) is edited, imported and
rendered as an ordered OUTLINE (``structure``) and graded against the flat
``criteria`` dict that the multi-dim LLM judge and the human grading form
consume. This module owns the shape of both and every pure transformation
between them, so the api, the workers and the extended overlay share one
implementation:

- ``structure`` (JSONB, nullable for legacy rows): ``{"version": 1, "nodes":
  [...]}`` — flat, depth-first, ordered. ``section`` nodes carry a heading and
  an optional ``note``; ``step`` nodes carry a schema ``key``, ``max_score``
  (Bewertungseinheiten, multiples of 0.5), an optional ``emphasis``
  (``"schwerpunkt"``) and guidance ``hints``.
- A step may list ``requirements`` (Anforderungen): the single performances
  it is made of, each with its own Bewertungseinheiten on the half-point
  grid. They add up to the step's ``max_score``. A requirement may be marked
  as judged on the candidate's own earlier decision (``standard:
  "folgerichtig"``) or as a definition (``element: "definition"``). A sheet
  whose steps all carry requirements can be graded per requirement
  (:func:`checklist_spec_from_structure`); the key is optional, and a step
  without it is graded as one number, as before.
- ``structure.placement`` (optional): ``"anywhere"`` says a step's points
  are earned wherever the answer makes its point, not only in the part of
  the answer that treats the step's question (keyword or argument sheets:
  every listed argument counts once, wherever it stands). Absent means the
  default: a point counts where the answer treats the step's question, in
  whatever order (:func:`sheet_placement`).
- ``criteria`` is DERIVED from ``structure`` on every write
  (``criteria_from_structure``); legacy rows without a structure keep their
  hand-written criteria and can be lifted with ``structure_from_flat_criteria``.
- ``grade_scale`` (JSONB, nullable): a per-rubric Notenschlüssel — 18
  non-decreasing thresholds (minimum points for Notenpunkte 1..18), a rounding
  rule and a pass grade. ``None`` means the default Falllösung table scaled to
  the rubric total.

Deliberately pydantic-free and SQLAlchemy-free at import time: the workers have
no pydantic dependency and both containers import this as
``from rubric_structure import ...`` with ``/shared`` on ``sys.path``.
"""

from __future__ import annotations

import math
import re
import unicodedata
from bisect import bisect_right
from typing import Any, Dict, Iterator, List, Optional, Tuple

STRUCTURE_VERSION = 1
NODE_KINDS = ("section", "step")
EMPHASIS_VALUES = ("schwerpunkt",)
ROUNDING_MODES = ("floor", "ceil", "nearest", "none")
# Identical to benger_extended.workers.bewertungsbogen_constants.STEP_KEY_PATTERN.
STEP_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_]*$")

MAX_NODES = 500
MAX_HINTS_PER_STEP = 20
MAX_REQUIREMENTS_PER_STEP = 12
# How a requirement is judged when not against the correct law: on the
# candidate's own earlier decision (the Folgefehler principle).
REQUIREMENT_STANDARDS = ("folgerichtig",)
# The one marked kind of requirement: the definition a step subsumes under.
REQUIREMENT_ELEMENTS = ("definition",)
# ``structure.placement``: where a step's point may stand in the answer.
PLACEMENT_ANYWHERE = "anywhere"
PLACEMENT_VALUES = (PLACEMENT_ANYWHERE,)
MAX_STEP_POINTS = 1000
MAX_LABEL_LEN = 20
MAX_TITLE_LEN = 500
MAX_NOTE_LEN = 500
MAX_HINT_LEN = 1000
GRADE_COUNT = 18

# The existing Falllösung table (FALLOESUNG_GRADE_TABLE upper bounds) expressed
# as MINIMUM points for Notenpunkte 1..18 on a 100-point total:
# 0-12→0, 13-25→1, 26-38→2, 39-49→3, 50-53→4, 54-56→5, 57-59→6, 60-63→7,
# 64-66→8, 67-69→9, 70-73→10, 74-76→11, 77-79→12, 80-83→13, 84-86→14,
# 87-89→15, 90-93→16, 94-96→17, 97-100→18.
DEFAULT_GRADE_THRESHOLDS = [13, 26, 39, 50, 54, 57, 60, 64, 67, 70, 74, 77, 80, 84, 87, 90, 94, 97]
DEFAULT_PASS_GRADE = 4
DEFAULT_ROUNDING = "floor"
DEFAULT_GRADE_UNIT = "BE"

# Named Notenschlüssel presets, expressed in PERCENT of the exam's point
# total. ``standard`` is exactly ``DEFAULT_GRADE_THRESHOLDS`` (the Falllösung
# table on 100), so an exam that picks it keeps today's grades bit for bit;
# ``uebungsklausur`` is the milder Übungsklausur key that passes at 40 %.
GRADE_SCALE_PRESETS: Dict[str, List[float]] = {
    "standard": [13, 26, 39, 50, 54, 57, 60, 64, 67, 70, 74, 77, 80, 84, 87, 90, 94, 97],
    "uebungsklausur": [10, 20, 30, 40, 44, 48, 52, 56, 60, 64, 68, 72, 76, 80, 84, 88, 92, 96],
}
DEFAULT_GRADE_PRESET = "standard"
GRADE_PRESET_PASS_GRADES = {"standard": 4, "uebungsklausur": 4}
# ``BE`` = absolute points against the sheet total (legacy, per-rubric);
# ``percent`` = share of whatever the sheet totals (the exam-level key, which
# survives a re-pointed rubric).
GRADE_UNITS = ("BE", "percent")
PERCENT_GRADE_UNIT = "percent"
GRADE_PRESET_NAMES = tuple(GRADE_SCALE_PRESETS) + ("custom",)

_STEP_KEY_ORDER = re.compile(r"^s(\d+)_")


# ---------------------------------------------------------------------------
# Step keys
# ---------------------------------------------------------------------------

_UMLAUTS = str.maketrans(
    {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "Ä": "ae", "Ö": "oe", "Ü": "ue"}
)


def slugify_step_key(title: str, index: int) -> str:
    """``"Anspruch entstanden (§ 433 II BGB)"`` → ``"s03_anspruch_entstanden_433_ii_bgb"``.

    Prefixing the 1-based index guarantees uniqueness and a stable step order
    even for duplicate titles; the result always matches STEP_KEY_PATTERN.

    Verbatim copy of ``benger_extended.workers.bewertungsbogen_constants
    .slugify_step_key`` so the AI generator's keys and the keys derived from a
    structure coincide (the generator's persistence invariant depends on it).
    """
    text = (title or "").translate(_UMLAUTS)
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    slug = f"s{index:02d}_{text}" if text else f"s{index:02d}_schritt"
    return slug[:60].rstrip("_")


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_half_multiple(value: float) -> bool:
    return math.isfinite(value) and abs(value * 2 - round(value * 2)) < 1e-9


def _coerce_points(value: Any) -> Any:
    """Half-point number as ``int`` when integral, else ``float``."""
    number = float(value)
    return int(number) if number.is_integer() else number


def format_points(value: Any) -> str:
    """``1`` → ``"1"``, ``0.5`` → ``"0.5"``, ``72.5`` → ``"72.5"`` (dot decimals)."""
    if value is None:
        return ""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if not math.isfinite(number):
        return str(value)
    if number.is_integer():
        return str(int(number))
    return f"{number:.4f}".rstrip("0").rstrip(".")


def _clean_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def iter_steps(structure: Optional[Dict[str, Any]]) -> Iterator[Dict[str, Any]]:
    """Yield the ``step`` nodes of a structure in document order."""
    if not isinstance(structure, dict):
        return
    for node in structure.get("nodes") or []:
        if isinstance(node, dict) and node.get("kind") == "step":
            yield node


def total_points_from_structure(structure: Optional[Dict[str, Any]]) -> Any:
    """Sum of the step max scores (exact for halves; ``int`` when integral)."""
    doubled = 0
    for step in iter_steps(structure):
        score = step.get("max_score")
        if _is_number(score):
            doubled += int(round(float(score) * 2))
    return _coerce_points(doubled / 2)


# ---------------------------------------------------------------------------
# Requirements of a step
# ---------------------------------------------------------------------------


def step_requirements(node: Any) -> List[Dict[str, Any]]:
    """The requirement objects of a step node (``[]`` for any other shape)."""
    requirements = node.get("requirements") if isinstance(node, dict) else None
    if not isinstance(requirements, list):
        return []
    return [r for r in requirements if isinstance(r, dict)]


def _requirement_errors(where: str, requirements: Any, max_score: Any) -> List[str]:
    """Contract violations of one step's ``requirements``."""
    if not isinstance(requirements, list):
        return [f"{where}: requirements must be a list"]
    if len(requirements) > MAX_REQUIREMENTS_PER_STEP:
        return [f"{where}: more than {MAX_REQUIREMENTS_PER_STEP} requirements"]
    errors: List[str] = []
    doubled = 0
    for position, requirement in enumerate(requirements, start=1):
        at = f"{where}, requirement {position}"
        if not isinstance(requirement, dict):
            errors.append(f"{at}: must be an object")
            continue
        text = requirement.get("text")
        if not isinstance(text, str) or not text.strip():
            errors.append(f"{at}: text must be a non-empty string")
        elif len(text.strip()) > MAX_HINT_LEN:
            errors.append(f"{at}: text exceeds {MAX_HINT_LEN} characters")
        points = requirement.get("points")
        if not _is_number(points) or not math.isfinite(float(points)) or float(points) <= 0:
            errors.append(f"{at}: points must be a number > 0")
        elif not _is_half_multiple(float(points)):
            errors.append(f"{at}: points must be a multiple of 0.5")
        else:
            doubled += int(round(float(points) * 2))
        standard = requirement.get("standard")
        if standard is not None and standard not in REQUIREMENT_STANDARDS:
            errors.append(
                f"{at}: standard must be null or one of {', '.join(REQUIREMENT_STANDARDS)}"
            )
        element = requirement.get("element")
        if element is not None and element not in REQUIREMENT_ELEMENTS:
            errors.append(
                f"{at}: element must be null or one of {', '.join(REQUIREMENT_ELEMENTS)}"
            )
    if (
        requirements
        and not errors
        and _is_number(max_score)
        and math.isfinite(float(max_score))
        and doubled != int(round(float(max_score) * 2))
    ):
        errors.append(
            f"{where}: the requirements add up to {format_points(doubled / 2)} BE, "
            f"the step carries {format_points(max_score)} BE"
        )
    return errors


def _normalized_requirements(requirements: Any) -> List[Dict[str, Any]]:
    """Canonical copies of a step's requirements; anything unusable is left out."""
    out: List[Dict[str, Any]] = []
    if not isinstance(requirements, list):
        return out
    for requirement in requirements:
        if not isinstance(requirement, dict):
            continue
        text = _clean_text(requirement.get("text"))
        points = requirement.get("points")
        if not text or not _is_number(points):
            continue
        standard = requirement.get("standard")
        element = requirement.get("element")
        out.append(
            {
                "text": text,
                "points": _coerce_points(points),
                "standard": standard if standard in REQUIREMENT_STANDARDS else None,
                "element": element if element in REQUIREMENT_ELEMENTS else None,
            }
        )
    return out


def requirement_lines(requirements: Any) -> List[str]:
    """One line per requirement with what it is worth and its marks:
    ``- [1] Text (1.5 BE; Definition; folgerichtig)``. The number is the
    requirement's position in its step, which is also its answer key
    (``b1``) when the sheet is graded per requirement."""
    lines: List[str] = []
    for position, requirement in enumerate(_normalized_requirements(requirements), start=1):
        marks = [f"{format_points(requirement['points'])} BE"]
        if requirement["element"] == "definition":
            marks.append("Definition")
        if requirement["standard"] == "folgerichtig":
            marks.append("folgerichtig")
        lines.append(f"- [{position}] {requirement['text']} ({'; '.join(marks)})")
    return lines


def has_requirements(structure: Any) -> bool:
    """Whether every step of ``structure`` lists requirements (and there is a
    step at all): such a sheet can be graded per requirement."""
    steps = list(iter_steps(structure))
    return bool(steps) and all(_normalized_requirements(step.get("requirements")) for step in steps)


# How the two requirement marks are read. A sheet rendered from its outline
# ends with the sentences its marks need.
REQUIREMENT_STANDARD_RULE = (
    'Anforderungen mit dem Vermerk "folgerichtig" werden auf der Grundlage der eigenen früheren '
    "Entscheidungen der Bearbeitung beurteilt, alle übrigen nach der zutreffenden Rechtslage."
)
REQUIREMENT_DEFINITION_RULE = (
    'Anforderungen mit dem Vermerk "Definition" sind erfüllt, wenn die Bearbeitung alle nummerierten '
    "Kernelemente wiedergibt, gleich in welcher Formulierung. Der Wortlaut der Musterlösung wird nicht verlangt, "
    "und eine anerkannte andere Fassung genügt."
)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------


def validate_structure(structure: Any) -> List[str]:
    """Contract violations of a structure (empty list == valid)."""
    errors: List[str] = []
    if not isinstance(structure, dict):
        return ["structure must be an object"]
    if structure.get("version") != STRUCTURE_VERSION:
        errors.append(f"structure.version must be {STRUCTURE_VERSION}")
    placement = structure.get("placement")
    if placement is not None and placement not in PLACEMENT_VALUES:
        errors.append(f"structure.placement must be one of {', '.join(PLACEMENT_VALUES)} or absent")
    nodes = structure.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        errors.append("structure.nodes must be a non-empty list")
        return errors
    if len(nodes) > MAX_NODES:
        errors.append(f"structure.nodes has {len(nodes)} entries, max {MAX_NODES}")
        return errors

    seen_ids: set = set()
    prev_level = -1
    step_count = 0
    for index, node in enumerate(nodes):
        where = f"node {index + 1}"
        if not isinstance(node, dict):
            errors.append(f"{where}: must be an object")
            prev_level = max(prev_level, 0)
            continue

        node_id = node.get("id")
        if not isinstance(node_id, str) or not node_id.strip():
            errors.append(f"{where}: id must be a non-empty string")
        elif node_id in seen_ids:
            errors.append(f"{where}: duplicate id {node_id!r}")
        else:
            seen_ids.add(node_id)

        level = node.get("level")
        if not isinstance(level, int) or isinstance(level, bool) or level < 0:
            errors.append(f"{where}: level must be an integer >= 0")
            level = prev_level if prev_level >= 0 else 0
        elif index == 0 and level != 0:
            errors.append(f"{where}: the first node must have level 0")
        elif level > prev_level + 1:
            errors.append(
                f"{where}: level {level} skips a depth (previous node has level {prev_level})"
            )
        prev_level = level

        kind = node.get("kind")
        if kind not in NODE_KINDS:
            errors.append(f"{where}: kind must be one of {', '.join(NODE_KINDS)}")

        label = node.get("label")
        if label is not None and (not isinstance(label, str) or len(label) > MAX_LABEL_LEN):
            errors.append(f"{where}: label must be a string of at most {MAX_LABEL_LEN} characters")

        title = node.get("title")
        if not isinstance(title, str) or not title.strip():
            errors.append(f"{where}: title must be a non-empty string")
        elif len(title.strip()) > MAX_TITLE_LEN:
            errors.append(f"{where}: title exceeds {MAX_TITLE_LEN} characters")

        note = node.get("note")
        if note is not None and (not isinstance(note, str) or len(note) > MAX_NOTE_LEN):
            errors.append(f"{where}: note must be a string of at most {MAX_NOTE_LEN} characters")

        if kind == "step":
            step_count += 1
            score = node.get("max_score")
            if not _is_number(score):
                errors.append(f"{where}: max_score must be a number")
            else:
                score_f = float(score)
                if not math.isfinite(score_f) or score_f <= 0:
                    errors.append(f"{where}: max_score must be > 0")
                elif not _is_half_multiple(score_f):
                    errors.append(f"{where}: max_score must be a multiple of 0.5")
                elif score_f > MAX_STEP_POINTS:
                    errors.append(f"{where}: max_score exceeds {MAX_STEP_POINTS}")
            emphasis = node.get("emphasis")
            if emphasis is not None and emphasis not in EMPHASIS_VALUES:
                errors.append(
                    f"{where}: emphasis must be null or one of {', '.join(EMPHASIS_VALUES)}"
                )
            hints = node.get("hints")
            if hints is not None:
                if not isinstance(hints, list):
                    errors.append(f"{where}: hints must be a list of strings")
                else:
                    if len(hints) > MAX_HINTS_PER_STEP:
                        errors.append(f"{where}: more than {MAX_HINTS_PER_STEP} hints")
                    for hint in hints:
                        if not isinstance(hint, str):
                            errors.append(f"{where}: hints must be strings")
                            break
                        if len(hint) > MAX_HINT_LEN:
                            errors.append(f"{where}: a hint exceeds {MAX_HINT_LEN} characters")
                            break
            key = node.get("key")
            if key is not None and not isinstance(key, str):
                errors.append(f"{where}: key must be a string")
            if node.get("requirements") is not None:
                errors.extend(_requirement_errors(where, node.get("requirements"), score))
        elif kind == "section":
            if node.get("requirements"):
                errors.append(f"{where}: section nodes carry no requirements")
            if node.get("max_score") is not None:
                errors.append(f"{where}: section nodes carry no max_score")
            if node.get("key") is not None:
                errors.append(f"{where}: section nodes carry no key")
            if node.get("hints"):
                errors.append(f"{where}: section nodes carry no hints (use note)")
            if node.get("emphasis") is not None:
                errors.append(f"{where}: section nodes carry no emphasis")

    if step_count == 0:
        errors.append("structure needs at least one step node with max_score")
    return errors


def is_percent_scale(scale: Any) -> bool:
    """``True`` when the scale's thresholds are PERCENT of the point total."""
    if not isinstance(scale, dict):
        return False
    unit = scale.get("unit")
    return isinstance(unit, str) and unit.strip().lower() == PERCENT_GRADE_UNIT


def validate_grade_scale(scale: Any, total_points: Any = None) -> List[str]:
    """Contract violations of a Notenschlüssel (empty list == valid).

    ``thresholds`` are the MINIMUM values for Notenpunkte 1..18 (exactly 18,
    non-decreasing). Two units:

    - ``"BE"`` (default, legacy per-rubric scales): absolute points, ``>= 0``
      and ``<= total_points`` when a total is given.
    - ``"percent"`` (the exam-level key): a share of whatever the sheet
      totals, ``0 < t <= 100``. A percent scale is valid on ANY total — that
      is the point of the unit — so the "exceeds the total" rule does not
      apply to it.

    ``preset`` names the key the thresholds came from (a
    ``GRADE_SCALE_PRESETS`` entry or ``"custom"``); it is informational and
    never overrides the thresholds.
    """
    errors: List[str] = []
    if not isinstance(scale, dict):
        return ["grade_scale must be an object"]

    percent = is_percent_scale(scale)
    thresholds = scale.get("thresholds")
    if not isinstance(thresholds, list) or len(thresholds) != GRADE_COUNT:
        errors.append(f"grade_scale.thresholds must list exactly {GRADE_COUNT} values")
    else:
        prev = None
        for i, value in enumerate(thresholds):
            if not _is_number(value) or not math.isfinite(float(value)):
                errors.append(f"grade_scale.thresholds[{i}] must be a number")
                prev = None
                continue
            value_f = float(value)
            if percent:
                if value_f <= 0 or value_f > 100:
                    errors.append(
                        f"grade_scale.thresholds[{i}] must be a percentage "
                        "greater than 0 and at most 100"
                    )
            else:
                if value_f < 0:
                    errors.append(f"grade_scale.thresholds[{i}] must be >= 0")
                if _is_number(total_points) and value_f > float(total_points):
                    errors.append(
                        f"grade_scale.thresholds[{i}] ({format_points(value_f)}) exceeds the "
                        f"total of {format_points(total_points)} points"
                    )
            if prev is not None and value_f < prev:
                errors.append(f"grade_scale.thresholds[{i}] is lower than its predecessor")
            prev = value_f

    preset = scale.get("preset")
    if preset is not None and preset not in GRADE_PRESET_NAMES:
        errors.append(
            "grade_scale.preset must be one of " + ", ".join(GRADE_PRESET_NAMES)
        )

    rounding = scale.get("rounding")
    if rounding is not None and rounding not in ROUNDING_MODES:
        errors.append(f"grade_scale.rounding must be one of {', '.join(ROUNDING_MODES)}")

    pass_grade = scale.get("pass_grade")
    if pass_grade is not None and (
        not isinstance(pass_grade, int)
        or isinstance(pass_grade, bool)
        or not 0 <= pass_grade <= GRADE_COUNT
    ):
        errors.append(f"grade_scale.pass_grade must be an integer between 0 and {GRADE_COUNT}")

    max_points = scale.get("max_points")
    if max_points is not None and (not _is_number(max_points) or float(max_points) <= 0):
        errors.append("grade_scale.max_points must be a positive number")

    unit = scale.get("unit")
    if unit is not None and (not isinstance(unit, str) or len(unit) > MAX_LABEL_LEN):
        errors.append(f"grade_scale.unit must be a string of at most {MAX_LABEL_LEN} characters")
    return errors


# ---------------------------------------------------------------------------
# Normalization + derivations
# ---------------------------------------------------------------------------


def normalize_grade_scale(scale: Dict[str, Any]) -> Dict[str, Any]:
    """Canonical copy of a (validated) Notenschlüssel for storage.

    ``{"unit", "thresholds", "rounding", "pass_grade"}`` with defaults filled
    in, thresholds coerced (int when integral) and ``max_points`` / ``preset``
    kept only when given. The UNIT survives verbatim: a ``"percent"`` key
    stays percent all the way into the JSONB column, and only
    ``effective_grade_scale`` projects it onto a concrete point total.
    """
    out: Dict[str, Any] = {
        "unit": _clean_text(scale.get("unit")) or DEFAULT_GRADE_UNIT,
        "thresholds": [
            _coerce_points(t) if _is_number(t) else t for t in (scale.get("thresholds") or [])
        ],
        "rounding": scale.get("rounding") if scale.get("rounding") in ROUNDING_MODES else DEFAULT_ROUNDING,
        "pass_grade": (
            scale["pass_grade"]
            if isinstance(scale.get("pass_grade"), int) and not isinstance(scale.get("pass_grade"), bool)
            else DEFAULT_PASS_GRADE
        ),
    }
    if scale.get("preset") in GRADE_PRESET_NAMES:
        out["preset"] = scale["preset"]
    if _is_number(scale.get("max_points")):
        out["max_points"] = _coerce_points(scale["max_points"])
    if grade_scale_is_default(scale):
        out[GRADE_SCALE_ORIGIN_KEY] = DEFAULT_GRADE_SCALE_ORIGIN
    return out


#: ``grade_scale.origin`` of a project key the platform wrote as the default
#: (``with_sheet_default_grade_scale``) rather than one somebody chose. Such
#: a key yields to a sheet's own key (``resolve_grade_scale``). Server-owned:
#: a key sent in a request body is always somebody's choice.
GRADE_SCALE_ORIGIN_KEY = "origin"
DEFAULT_GRADE_SCALE_ORIGIN = "default"


def grade_scale_is_default(scale: Any) -> bool:
    """Whether ``scale`` is a project key the platform wrote as the default."""
    return (
        isinstance(scale, dict)
        and scale.get(GRADE_SCALE_ORIGIN_KEY) == DEFAULT_GRADE_SCALE_ORIGIN
    )


def grade_scale_from_preset(
    preset: str = DEFAULT_GRADE_PRESET, *, pass_grade: Optional[int] = None
) -> Dict[str, Any]:
    """A percent Notenschlüssel for one of the named presets.

    ``standard`` reproduces the platform default exactly (on a 100-point
    sheet its point thresholds are ``DEFAULT_GRADE_THRESHOLDS``), so storing
    it on an exam changes no grade.
    """
    if preset not in GRADE_SCALE_PRESETS:
        raise ValueError(f"unknown grade scale preset {preset!r}")
    return {
        "unit": PERCENT_GRADE_UNIT,
        "preset": preset,
        "thresholds": list(GRADE_SCALE_PRESETS[preset]),
        "rounding": DEFAULT_ROUNDING,
        "pass_grade": (
            pass_grade
            if isinstance(pass_grade, int) and not isinstance(pass_grade, bool)
            else GRADE_PRESET_PASS_GRADES.get(preset, DEFAULT_PASS_GRADE)
        ),
    }


def normalize_structure(structure: Dict[str, Any]) -> Dict[str, Any]:
    """Canonical copy of a (validated) structure.

    Trims strings, coerces ``max_score`` (int when integral), drops empty
    hints, keeps a valid ``placement``, assigns ids ``n1..nN`` and ALWAYS
    regenerates the step keys from
    (title, step ordinal). Client-supplied keys are ignored: keys are a
    server-side derivation and editors must not assume key stability across
    edits (old gradings keep their own ``details.scores`` snapshot). A step
    keeps a ``requirements`` key only when it lists some, so a sheet without
    requirements normalizes to what it always did.
    """
    nodes_out: List[Dict[str, Any]] = []
    step_ordinal = 0
    for index, node in enumerate(structure.get("nodes") or []):
        if not isinstance(node, dict):
            continue
        kind = node.get("kind")
        level = node.get("level")
        level = int(level) if _is_number(level) and level >= 0 else 0
        note = _clean_text(node.get("note")) or None
        out: Dict[str, Any] = {
            "id": f"n{len(nodes_out) + 1}",
            "level": level,
            "kind": kind,
            "label": _clean_text(node.get("label")),
            "title": _clean_text(node.get("title")),
            "note": note,
        }
        if kind == "step":
            step_ordinal += 1
            out["key"] = slugify_step_key(out["title"], step_ordinal)
            score = node.get("max_score")
            out["max_score"] = _coerce_points(score) if _is_number(score) else score
            out["emphasis"] = (
                node.get("emphasis") if node.get("emphasis") in EMPHASIS_VALUES else None
            )
            hints = node.get("hints") if isinstance(node.get("hints"), list) else []
            out["hints"] = [
                _clean_text(hint) for hint in hints if isinstance(hint, str) and hint.strip()
            ]
            requirements = _normalized_requirements(node.get("requirements"))
            if requirements:
                out["requirements"] = requirements
        nodes_out.append(out)
    normalized: Dict[str, Any] = {"version": STRUCTURE_VERSION, "nodes": nodes_out}
    if structure.get("placement") in PLACEMENT_VALUES:
        normalized["placement"] = structure["placement"]
    return normalized


def sheet_placement(structure: Any) -> Optional[str]:
    """The sheet's ``placement`` (:data:`PLACEMENT_ANYWHERE`), else None for
    the default rule (also for a missing or unreadable structure)."""
    if isinstance(structure, dict) and structure.get("placement") in PLACEMENT_VALUES:
        return structure["placement"]
    return None


def _ancestor_chain(nodes: List[Dict[str, Any]], index: int) -> List[Dict[str, Any]]:
    """Nearest preceding node per level below the node at ``index``."""
    node = nodes[index]
    level = node.get("level") or 0
    chain: List[Dict[str, Any]] = []
    want = level - 1
    for prev in reversed(nodes[:index]):
        prev_level = prev.get("level") or 0
        if prev_level == want:
            chain.append(prev)
            want -= 1
            if want < 0:
                break
    chain.reverse()
    return chain


def _heading(node: Dict[str, Any], *, with_note: bool = False) -> str:
    label = _clean_text(node.get("label"))
    title = _clean_text(node.get("title"))
    text = f"{label} {title}".strip() if label else title
    note = _clean_text(node.get("note"))
    if with_note and note:
        text = f"{text} ({note})"
    return text


def criteria_from_structure(structure: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Flat judge/human criteria ``{key: {name, description, rubric, max_score}}``.

    Depth-first order; ``name`` is the step title, ``description`` the hint
    bullets, ``rubric`` factual prose the judge reads: the ancestor context
    (section notes in parentheses), the Gliederungspunkt with its BE budget,
    the Schwerpunkt marker, the hints and the step's requirements with their
    BE.
    """
    nodes = [n for n in (structure.get("nodes") or []) if isinstance(n, dict)]
    criteria: Dict[str, Dict[str, Any]] = {}
    step_ordinal = 0
    for index, node in enumerate(nodes):
        if node.get("kind") != "step":
            continue
        step_ordinal += 1
        title = _clean_text(node.get("title"))
        key = node.get("key") or slugify_step_key(title, step_ordinal)
        hints = [
            _clean_text(h) for h in (node.get("hints") or []) if isinstance(h, str) and h.strip()
        ]
        lines: List[str] = []
        chain = _ancestor_chain(nodes, index)
        if chain:
            lines.append(
                "Kontext: " + " › ".join(_heading(a, with_note=True) for a in chain)
            )
        budget = format_points(node.get("max_score"))
        lines.append(
            f"Gliederungspunkt: {_heading(node)} — max. {budget} BE (halbe BE zulässig)"
        )
        note = _clean_text(node.get("note"))
        if note:
            lines.append(f"Anmerkung: {note}")
        if node.get("emphasis") == "schwerpunkt":
            lines.append("Schwerpunkt der Klausur: ausführliche Prüfung erwartet.")
        if hints:
            lines.append("Hinweise:")
            lines.extend(f"- {h}" for h in hints)
        requirements = requirement_lines(node.get("requirements"))
        if requirements:
            lines.append(f"Anforderungen (volle {budget} BE, wenn alle erfüllt):")
            lines.extend(requirements)
        criteria[key] = {
            "name": title,
            "description": "\n".join(hints),
            "rubric": "\n".join(lines),
            "max_score": node.get("max_score"),
        }
    return criteria


def structure_without_guidance(structure: Any) -> Any:
    """A copy of ``structure`` without the guidance text of its nodes.

    Drops every step's ``hints``, every node's ``note`` and the text of every
    requirement: that text spells out the expected solution, so it is
    reference content. Titles, labels, levels, keys, budgets and the
    Schwerpunkt marker stay, and so do the requirements' BE and marks, so a
    filled sheet still renders step by step and requirement by requirement.
    Non-dict input is returned untouched.
    """
    if not isinstance(structure, dict):
        return structure
    nodes = []
    for node in structure.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        out = {**node, "note": None}
        if "hints" in out:
            out["hints"] = []
        if "requirements" in out:
            out["requirements"] = [{**r, "text": ""} for r in step_requirements(node)]
        nodes.append(out)
    return {**structure, "nodes": nodes}


def criteria_without_guidance(criteria: Any) -> Any:
    """A copy of flat ``criteria`` keeping only each step's name and budget.

    ``description`` holds the hints and ``rubric`` the judge prose built from
    notes and hints (legacy sheets render both as hints), so both are
    emptied. Non-dict input is returned untouched.
    """
    if not isinstance(criteria, dict):
        return criteria
    cleaned: Dict[str, Any] = {}
    for key, value in criteria.items():
        if isinstance(value, dict):
            value = {**value, "description": "", "rubric": ""}
        cleaned[key] = value
    return cleaned


def _flat_sort_key(item: Tuple[str, Any]) -> Tuple[int, int]:
    match = _STEP_KEY_ORDER.match(item[0] or "")
    return (0, int(match.group(1))) if match else (1, 0)


def order_criteria_keys(
    criteria: Any, structure: Optional[Dict[str, Any]] = None
) -> List[str]:
    """Keys of ``criteria`` in Bewertungsbogen order.

    JSONB does not keep object key order (Postgres stores keys by length,
    then bytes), so a rubric row's flat ``criteria`` come back scrambled.
    The structure is the order carrier: the keys of its ``step`` nodes first,
    in outline order (only those present in ``criteria``), then the remaining
    keys by their ``s<NN>_`` ordinal when EVERY remaining key carries one,
    else in stored order. Non-dict ``criteria`` yield ``[]``.

    Why the all-or-nothing rule differs from ``structure_from_flat_criteria``
    (which sorts as soon as ANY key carries the ordinal, via
    ``_flat_sort_key``): the lift builds a NEW outline from a legacy sheet
    and may push unprefixed leftovers to the end, because that outline is
    then reviewed and re-keyed anyway. This helper orders keys for display
    and grading of an EXISTING sheet, where a mixed key set means the
    ordinals are not the sheet's ordering (hand-edited or config-authored
    criteria), so the stored order is the only faithful one. The Korrektur
    grading form and the extended human-grading router order with these
    semantics; keep them in step.
    """
    if not isinstance(criteria, dict):
        return []
    ordered: List[str] = []
    if isinstance(structure, dict):
        for node in structure.get("nodes") or []:
            if isinstance(node, dict) and node.get("kind") == "step":
                key = node.get("key")
                if key in criteria and key not in ordered:
                    ordered.append(key)
    remaining = [k for k in criteria if k not in ordered]
    if remaining and all(_STEP_KEY_ORDER.match(str(k)) for k in remaining):
        remaining.sort(key=lambda k: int(_STEP_KEY_ORDER.match(str(k)).group(1)))
    return ordered + remaining


def structure_from_flat_criteria(criteria: Any) -> Dict[str, Any]:
    """Lift legacy flat criteria into level-0 step nodes (lossy by design).

    Ordered by the ``s<NN>_`` key prefix when present (JSONB objects do not
    keep key order), else insertion order. ``title = name or key``; hints are
    the description plus the rubric lines. Entries without a usable
    ``max_score`` never drove grading and are skipped.
    """
    items = list((criteria or {}).items()) if isinstance(criteria, dict) else []
    if any(_STEP_KEY_ORDER.match(str(k)) for k, _ in items):
        items.sort(key=_flat_sort_key)
    nodes: List[Dict[str, Any]] = []
    for key, step in items:
        if not isinstance(step, dict):
            continue
        score = step.get("max_score")
        if not _is_number(score) or float(score) <= 0:
            continue
        hints: List[str] = []
        for text in (step.get("description"), step.get("rubric")):
            for line in _clean_text(text).splitlines():
                line = line.strip()
                if line and line not in hints:
                    hints.append(line)
        nodes.append(
            {
                "id": f"n{len(nodes) + 1}",
                "level": 0,
                "kind": "step",
                "label": "",
                "title": _clean_text(step.get("name")) or str(key),
                "note": None,
                "key": str(key),
                "max_score": _coerce_points(score),
                "emphasis": None,
                "hints": hints[:MAX_HINTS_PER_STEP],
            }
        )
    return {"version": STRUCTURE_VERSION, "nodes": nodes}


# ---------------------------------------------------------------------------
# Rendering (prompt injection + task.data mirror)
# ---------------------------------------------------------------------------


def render_flat_criteria_text(criteria: Any) -> str:
    """Generic rendering of flat criteria (the pre-structure judge fallback).

    The ``[Schlüssel: …]`` suffix lets the model map each step to its schema
    key. Byte-identical to the former ``cell_evaluator._render_rubric_text``
    criteria branch.
    """
    lines = []
    for i, (key, step) in enumerate((criteria or {}).items(), start=1):
        if not isinstance(step, dict):
            continue
        name = step.get("name") or key
        pts = step.get("max_score")
        lines.append(f"{i}. {name} ({pts} Punkte) [Schlüssel: {key}]")
        for text in (step.get("description"), step.get("rubric")):
            text = (text or "").strip()
            for ln in text.splitlines():
                lines.append(f"   {ln}")
    return "\n".join(lines)


def render_grade_scale_text(scale: Dict[str, Any]) -> str:
    """``NOTENSCHLÜSSEL`` block for an effective scale (see ``effective_grade_scale``)."""
    unit = scale.get("unit") or DEFAULT_GRADE_UNIT
    thresholds = scale.get("thresholds") or []
    parts = [f"0 NP unter {format_points(thresholds[0])} {unit}"] if thresholds else []
    for grade, minimum in enumerate(thresholds, start=1):
        parts.append(f"{grade} NP ab {format_points(minimum)} {unit}")
    rounding = scale.get("rounding") or DEFAULT_ROUNDING
    rounding_text = {
        "floor": f"halbe {unit} werden abgerundet",
        "ceil": f"halbe {unit} werden aufgerundet",
        "nearest": f"halbe {unit} werden kaufmännisch gerundet",
        "none": "keine Rundung",
    }.get(rounding, "keine Rundung")
    pass_grade = scale.get("pass_grade")
    if pass_grade is None:
        pass_grade = DEFAULT_PASS_GRADE
    lines = [
        f"NOTENSCHLÜSSEL ({unit} → Notenpunkte): " + "; ".join(parts),
        f"Rundung: {rounding_text}.",
        f"Bestanden ab {pass_grade} Notenpunkten.",
    ]
    return "\n".join(lines)


def render_structure_text(
    structure: Dict[str, Any],
    total_points: Any,
    grade_scale: Optional[Dict[str, Any]] = None,
    *,
    title: Optional[str] = None,
    include_grade_scale: bool = False,
) -> str:
    """Indented outline for prompt injection and the task.data mirror.

    Two spaces per level; steps end in ``(N BE) [Schlüssel: key]`` with a
    ``SCHWERPUNKT`` marker when emphasised and ``– Hinweis:`` lines below,
    then the step's requirements, one numbered line each with its BE. Where a
    requirement carries a mark (``folgerichtig``, ``Definition``), the sheet
    ends with the sentence that says how the mark is read.
    Dot decimals on purpose: the judge emits JSON numbers. The optional
    trailing Notenschlüssel block is for the task.data mirror only; the judge
    prompt omits it because the grade is derived server-side.
    """
    total = format_points(total_points) if total_points is not None else format_points(
        total_points_from_structure(structure)
    )
    header_title = _clean_text(title)
    header = (
        f"BEWERTUNGSBOGEN: {header_title} (insgesamt {total} BE; halbe BE zulässig)"
        if header_title
        else f"BEWERTUNGSBOGEN (insgesamt {total} BE; halbe BE zulässig)"
    )
    lines = [header]
    marks: set = set()
    for node in structure.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        indent = "  " * int(node.get("level") or 0)
        if node.get("kind") == "step":
            marker = " SCHWERPUNKT" if node.get("emphasis") == "schwerpunkt" else ""
            lines.append(
                f"{indent}{_heading(node)} ({format_points(node.get('max_score'))} BE)"
                f"{marker} [Schlüssel: {node.get('key')}]"
            )
            note = _clean_text(node.get("note"))
            if note:
                lines.append(f"{indent}  – Anmerkung: {note}")
            for hint in node.get("hints") or []:
                hint = _clean_text(hint)
                if hint:
                    lines.append(f"{indent}  – Hinweis: {hint}")
            requirements = _normalized_requirements(node.get("requirements"))
            if requirements:
                lines.append(f"{indent}  Anforderungen:")
                lines.extend(f"{indent}  {line}" for line in requirement_lines(requirements))
                marks.update(r["standard"] for r in requirements if r["standard"])
                marks.update(r["element"] for r in requirements if r["element"])
        else:
            lines.append(f"{indent}{_heading(node, with_note=True)}")
    closing = [
        rule
        for mark, rule in (
            ("folgerichtig", REQUIREMENT_STANDARD_RULE),
            ("definition", REQUIREMENT_DEFINITION_RULE),
        )
        if mark in marks
    ]
    if closing:
        lines.append("")
        lines.extend(closing)
    if include_grade_scale:
        lines.append("")
        lines.append(render_grade_scale_text(effective_grade_scale(grade_scale, total_points)))
    return "\n".join(lines)


def rubric_prompt_text(
    rubric: Any,
    include_grade_scale: bool = False,
    project_config: Any = None,
    alternatives: str = "branch",
) -> str:
    """Judge-facing text of a rubric row (or row-like object).

    Precedence: a pre-rendered ``generation_metadata.rendered_text`` (written
    by the AI generator; carries document-level context the structure cannot)
    → the structure outline → the flat criteria. A malformed structure falls
    through to the flat rendering instead of raising.

    ``alternatives`` picks between the two texts a generated sheet with
    alternative solution paths (Weichenstellungen) is stored with:
    ``"branch"`` (``rendered_text``) lists every path's steps under their own
    keys, for a judge that scores each path; ``"replace"``
    (``rendered_text_replace``) tells the judge to score another path's work
    on the steps it replaces, for a judge whose answer holds the regular
    steps only. A row without the second text has one text for both.

    With ``include_grade_scale`` the outline ends in the Notenschlüssel that
    grades this rubric (``resolve_grade_scale``: the exam's key in
    ``project_config``, else the rubric's own, else the standard key).
    """
    metadata = getattr(rubric, "generation_metadata", None) or {}
    if not isinstance(metadata, dict):
        metadata = {}
    rendered = metadata.get("rendered_text")
    if isinstance(rendered, str) and rendered.strip():
        replace = metadata.get("rendered_text_replace")
        if alternatives == "replace" and isinstance(replace, str) and replace.strip():
            return replace
        return rendered

    structure = getattr(rubric, "structure", None)
    if isinstance(structure, dict) and not validate_structure(structure):
        try:
            return render_structure_text(
                structure,
                getattr(rubric, "total_points", None),
                resolve_grade_scale(project_config, rubric),
                title=getattr(rubric, "title", None),
                include_grade_scale=include_grade_scale,
            )
        except Exception:  # pragma: no cover - defensive, falls through to flat
            pass
    return render_flat_criteria_text(getattr(rubric, "criteria", None))


# ---------------------------------------------------------------------------
# Grading per requirement
# ---------------------------------------------------------------------------

# The work result a sheet without declared work results is filed under.
_DEFAULT_WORK_RESULT = {"id": "P1", "bezeichnung": "Gutachten", "art": "gutachten", "fundstelle_aufgabe": None}


def checklist_spec_from_structure(structure: Any) -> Optional[Dict[str, Any]]:
    """The requirement-level scoring data of an outline, or ``None``.

    The shape ``ml_evaluation.checklist_scoring`` grades against (its
    ``checklist_spec``): the steps in outline order, each with its
    requirements and their share of the step. Only a sheet whose steps ALL
    list requirements has one; any other sheet is graded as one number per
    step. An outline knows no alternative solution paths
    (Weichenstellungen) and no parts owed in an auxiliary opinion, so the
    spec carries none. Requirement keys are the step key plus ``__b<n>``,
    the position being the requirement's answer key ``b<n>``.
    """
    if not isinstance(structure, dict) or validate_structure(structure) or not has_requirements(structure):
        return None
    steps: Dict[str, Dict[str, Any]] = {}
    order: List[str] = []
    step_ordinal = 0
    for node in iter_steps(structure):
        step_ordinal += 1
        title = _clean_text(node.get("title"))
        key = node.get("key") or slugify_step_key(title, step_ordinal)
        max_score = float(node.get("max_score"))
        steps[key] = {
            "step_id": str(node.get("id") or key),
            "name": title,
            "max_score": max_score,
            "anforderungen": [
                {
                    "key": f"{key}__b{position}",
                    "id": None,
                    "text": requirement["text"],
                    "share": float(requirement["points"]) / max_score,
                    "punkte": requirement["points"],
                    "massstab": requirement["standard"] or "richtig",
                    "element": requirement["element"],
                }
                for position, requirement in enumerate(
                    _normalized_requirements(node.get("requirements")), start=1
                )
            ],
            "keine_punkte": None,
            "weichenstellung": None,
            "arbeitsergebnis_id": _DEFAULT_WORK_RESULT["id"],
            "hilfsgutachten": None,
        }
        order.append(key)
    return {
        "version": 1,
        "source": "structure",
        "total_points": float(total_points_from_structure(structure)),
        "order": order,
        "steps": steps,
        "loesungsweg_steps": {},
        "weichenstellungen": [],
        "arbeitsergebnisse": [{**_DEFAULT_WORK_RESULT, "step_keys": list(order)}],
        "hilfsgutachten": {"verlangt": False, "wortlaut": None},
    }


def stored_checklist_spec(rubric: Any) -> Optional[Dict[str, Any]]:
    """The scoring data a generator stored with a rubric row
    (``generation_metadata.checklist_spec``, written next to
    ``rendered_text``), or ``None``.

    It counts only while the row still carries the text it was rendered
    with: an edit of the outline drops both
    (``task_rubric_service.edit_task_rubric``), and a row edited before that
    rule holds a spec that no longer describes the outline."""
    metadata = getattr(rubric, "generation_metadata", None)
    if not isinstance(metadata, dict):
        return None
    spec = metadata.get("checklist_spec")
    rendered = metadata.get("rendered_text")
    if (
        isinstance(spec, dict)
        and isinstance(rendered, str)
        and rendered.strip()
        and not metadata.get("rendered_text_invalidated_by_edit")
    ):
        return spec
    return None


def rubric_checklist_spec(rubric: Any) -> Optional[Dict[str, Any]]:
    """The requirement-level scoring data of a rubric row, or ``None`` for a
    sheet that is graded as one number per step.

    A sheet is graded per requirement when every step of its OUTLINE lists
    requirements (:func:`has_requirements`). A sheet without them keeps one
    number per step, as before core 2.51, also when an earlier generator
    version stored scoring data beside an outline that carries its
    requirements as hint lines only.

    For a sheet with requirements the generator's own spec comes first
    (:func:`stored_checklist_spec`): it also knows the sheet's alternative
    solution paths and the parts owed in an auxiliary opinion. Without one
    the spec is built from the outline
    (:func:`checklist_spec_from_structure`).
    """
    structure = getattr(rubric, "structure", None)
    if not has_requirements(structure):
        return None
    return stored_checklist_spec(rubric) or checklist_spec_from_structure(structure)


def _loaded_project_config(task: Any) -> Any:
    """The task's ``project.evaluation_config`` when the project is already
    loaded. Never lazy-loads: an async session cannot, mid-request."""
    try:
        from sqlalchemy import inspect as sa_inspect
        from sqlalchemy.orm.base import NO_VALUE

        state = sa_inspect(task, raiseerr=False)
    except Exception:  # pragma: no cover - SQLAlchemy is always installed
        state = None
    if state is None:
        project = getattr(task, "project", None)
    else:
        attr = state.attrs.get("project")
        project = attr.loaded_value if attr is not None else None
        if project is NO_VALUE:
            project = None
    return getattr(project, "evaluation_config", None)


#: Evaluation methods that grade on a scale of their own (e.g. a note sur 20
#: from a barème), never on the Notenschlüssel. The package that ships such a
#: method registers it at import time (``register_own_scale_metric``); the
#: platform names none and only skips the key for an exam graded by nothing
#: else (see ``grade_scale_applies``).
_OWN_SCALE_METRICS: set[str] = set()


def register_own_scale_metric(metric: str) -> None:
    """Declare that ``metric`` grades on its own scale, not on the
    Notenschlüssel. Registering twice is a no-op (reload-safe in dev)."""
    _OWN_SCALE_METRICS.add(metric)


def unregister_own_scale_metric(metric: str) -> None:
    _OWN_SCALE_METRICS.discard(metric)


def metric_has_own_scale(metric: Optional[str]) -> bool:
    """Whether ``metric`` is registered as grading on its own scale."""
    return bool(metric) and metric in _OWN_SCALE_METRICS


#: Methods besides the grading-sheet ones (``grades_on_sheet``) that turn
#: points into Notenpunkte off the project's Notenschlüssel: the Falllösung
#: judge and its human Korrektur. An overlay adds its own with
#: ``register_key_grading_metric``.
_KEY_GRADING_METRICS: set[str] = {"llm_judge_falloesung", "korrektur_falloesung"}


def register_key_grading_metric(metric: str) -> None:
    """Declare that ``metric`` grades off the project's Notenschlüssel.
    Registering twice is a no-op (reload-safe in dev)."""
    _KEY_GRADING_METRICS.add(metric)


def unregister_key_grading_metric(metric: str) -> None:
    _KEY_GRADING_METRICS.discard(metric)


def key_grading_metrics() -> frozenset:
    """The metrics besides the grading-sheet ones that give Notenpunkte off
    the project's key (``register_key_grading_metric``)."""
    return frozenset(_KEY_GRADING_METRICS)


def grade_scale_applies(project_config: Any) -> bool:
    """Whether the Notenschlüssel (Notenpunkte 0-18) grades this project.

    False only when the project has enabled evaluation methods and every one
    of them grades on its own scale (``metric_has_own_scale``): then no grade is
    ever read off the key, and showing it next to a sheet would state a
    German grade scale the exam does not use. A project without methods, or
    with any other method, keeps the key. ``project_config`` is the raw
    ``Project.evaluation_config`` document (or ``None``).
    """
    if not isinstance(project_config, dict):
        return True
    configs = project_config.get("evaluation_configs")
    if not isinstance(configs, list):
        return True
    enabled = [
        c
        for c in configs
        if isinstance(c, dict) and c.get("enabled") is not False and c.get("metric")
    ]
    if not enabled:
        return True
    return not all(metric_has_own_scale(c.get("metric")) for c in enabled)


#: The Notenschlüssel a project created from 2.109 on gets when it starts to
#: grade on a grading sheet without a key of its own: the key examiners use
#: for their exams, which passes at 40 %. Projects created before keep the
#: platform default (``standard``, 50 %) when they store no key.
SHEET_DEFAULT_GRADE_PRESET = "uebungsklausur"

#: The ``evaluation_config`` key that marks a project created from 2.109 on,
#: the only projects ``with_sheet_default_grade_scale`` gives the 40 % key.
#: Server-owned: written at creation (``with_sheet_default_marker``), kept by
#: every write and never taken from a request body.
SHEET_DEFAULT_MARKER_KEY = "grade_scale_default"

#: The human grading by Bewertungsbogen, which grades on the task's sheet
#: like the sheet judges do.
HUMAN_SHEET_METRIC = "korrektur_custom"


def with_sheet_default_marker(config: Any) -> Dict[str, Any]:
    """``config`` (an ``evaluation_config`` document or ``None``) marked as a
    project that gets the 40 % key with its first grading-sheet method.
    Returns a new dict; the input is not mutated."""
    out = dict(config) if isinstance(config, dict) else {}
    out[SHEET_DEFAULT_MARKER_KEY] = SHEET_DEFAULT_GRADE_PRESET
    return out


def grades_on_sheet(project_config: Any) -> bool:
    """Whether this ``evaluation_config`` has a method that grades on the
    task's grading sheet and reads its grade off the Notenschlüssel: a sheet
    judge (``task_rubric_resolution.is_rubric_judge``) or the human
    Korrektur by Bewertungsbogen, switched on or not, unless the method
    grades on a scale of its own (``metric_has_own_scale``)."""
    from task_rubric_resolution import is_rubric_judge

    if not isinstance(project_config, dict):
        return False
    configs = project_config.get("evaluation_configs")
    if not isinstance(configs, list):
        return False
    return any(
        isinstance(c, dict)
        and not metric_has_own_scale(c.get("metric"))
        and (is_rubric_judge(c) or c.get("metric") == HUMAN_SHEET_METRIC)
        for c in configs
    )


def reads_grade_scale(project_config: Any) -> bool:
    """Whether an enabled method of this ``evaluation_config`` other than a
    grading-sheet one gives Notenpunkte off the Notenschlüssel (Falllösung,
    or a method registered with ``register_key_grading_metric``). Metrics
    that give no Notenpunkte (bleu, exact_match, a classic judge) do not."""
    if not isinstance(project_config, dict):
        return False
    configs = project_config.get("evaluation_configs")
    if not isinstance(configs, list):
        return False
    return any(
        isinstance(c, dict)
        and c.get("enabled") is not False
        and c.get("metric") in _KEY_GRADING_METRICS
        and not metric_has_own_scale(c.get("metric"))
        for c in configs
    )


def with_sheet_default_grade_scale(
    stored_config: Any,
    written_config: Any,
    body: Any = None,
    *,
    key_graded: Optional[bool] = None,
) -> Any:
    """The written ``evaluation_config`` with the 40 % key when this write
    gives a marked project its first grading-sheet method.

    Only a project marked with ``SHEET_DEFAULT_MARKER_KEY`` gets the key
    (``SHEET_DEFAULT_GRADE_PRESET``): the stored document carries the mark,
    or, when the project is being created (``stored_config`` is ``None``),
    the written one. The key is then written only when the stored document
    had no sheet method (``grades_on_sheet``) and no enabled method that
    already gave Notenpunkte off the key (``reads_grade_scale``) to stored
    gradings, the
    written one has a sheet method, neither stores a key, the request did
    not send one (``body``, the request's own document, saying anything
    about ``grade_scale`` is a choice, an explicit null included) and
    nobody ever set or cleared the key (an entry in ``grade_scale_history``
    of either document). Any other write is returned unchanged, so a key
    someone chose is never replaced and no grade a project already gives
    moves.

    ``key_graded`` says whether such a method already graded something
    (``task_rubric_service.project_has_key_gradings``): ``False`` lets the
    key through, since no grade can move; ``None`` (not checked) keeps the
    project on its key, as when it did grade. Writers that hold a session
    use ``task_rubric_service.sheet_default_grade_scale(_sync)``, which
    checks it.

    The key carries the default origin (``grade_scale_is_default``), so a
    sheet with a key of its own keeps grading on it, whether the sheet came
    before the method or after (``resolve_grade_scale``).

    Pure: returns a new document when it adds the key, never mutates its
    inputs. Call it before ``grade_scale_history.apply_grade_scale_write``,
    which then records the new key in the trail.
    """
    from grade_scale_history import GRADE_SCALE_KEY, HISTORY_KEY

    if not isinstance(written_config, dict):
        return written_config
    marked = written_config if stored_config is None else stored_config
    if (
        not isinstance(marked, dict)
        or marked.get(SHEET_DEFAULT_MARKER_KEY) != SHEET_DEFAULT_GRADE_PRESET
    ):
        return written_config
    stored = stored_config if isinstance(stored_config, dict) else {}
    if isinstance(body, dict) and GRADE_SCALE_KEY in body:
        return written_config
    if written_config.get(GRADE_SCALE_KEY) is not None:
        return written_config
    if (
        stored.get(GRADE_SCALE_KEY) is not None
        or stored.get(HISTORY_KEY)
        or written_config.get(HISTORY_KEY)
    ):
        return written_config
    if (
        grades_on_sheet(stored)
        or (reads_grade_scale(stored) and key_graded is not False)
        or not grades_on_sheet(written_config)
    ):
        return written_config
    out = dict(written_config)
    out[GRADE_SCALE_KEY] = {
        **grade_scale_from_preset(SHEET_DEFAULT_GRADE_PRESET),
        GRADE_SCALE_ORIGIN_KEY: DEFAULT_GRADE_SCALE_ORIGIN,
    }
    return out


def rubric_mirror_text(rubric: Any, project_config: Any) -> str:
    """The ``task.data["bewertungsbogen"]`` text of a sheet: its rendering,
    ending in the key that grades the exam where one does
    (``grade_scale_applies``)."""
    return rubric_prompt_text(
        rubric,
        include_grade_scale=grade_scale_applies(project_config),
        project_config=project_config,
    )


def mirror_rubric_into_task_data(task: Any, rubric: Any, project_config: Any = None) -> None:
    """Mirror the ACTIVE rubric into ``task.data["bewertungsbogen"]``.

    The Bewertungsbogen belongs next to Sachverhalt and Musterlösung as
    task-level data (visible on the data page, included in task exports,
    referenceable as ``$bewertungsbogen`` in prompt structures). The
    ``task_rubrics`` row stays the source of truth; this is a synced snapshot
    of the active rubric's rendering with the Notenschlüssel that grades it:
    the exam's key (``project_config``, the project's ``evaluation_config``;
    when omitted, taken from ``task.project`` if that is loaded), else the
    rubric's own, else the standard key. A project whose methods all grade
    on their own scale gets the sheet without a key (``grade_scale_applies``).
    Pass ``rubric=None`` when no active rubric remains to remove the key.
    Callers must be in a session that will be committed.
    """
    from sqlalchemy.orm.attributes import flag_modified

    data = dict(task.data or {})
    if rubric is None:
        if "bewertungsbogen" not in data:
            return
        data.pop("bewertungsbogen", None)
    else:
        if project_config is None:
            project_config = _loaded_project_config(task)
        data["bewertungsbogen"] = rubric_mirror_text(rubric, project_config)
    task.data = data
    flag_modified(task, "data")


# ---------------------------------------------------------------------------
# Grades (Notenpunkte)
# ---------------------------------------------------------------------------


def effective_grade_scale(scale: Any, total_points: Any) -> Dict[str, Any]:
    """The scale actually applied, projected onto ``total_points``.

    ``source`` is ``"rubric"`` when an explicit scale was handed in (the
    caller knows whether it came from the exam key or the sheet — see
    ``grade_for_rubric``), ``"default"`` when the standard preset is used.

    A ``unit: "percent"`` scale is converted to POINTS here
    (``t / 100 * total_points``) and the returned unit is ``"BE"``, so every
    downstream reader (grade computation, ``render_grade_scale_text``) works
    in one unit. ``source_unit`` records what came in.
    """
    total = float(total_points) if _is_number(total_points) and float(total_points) > 0 else 100.0
    if isinstance(scale, dict) and isinstance(scale.get("thresholds"), list) and len(
        scale["thresholds"]
    ) == GRADE_COUNT:
        percent = is_percent_scale(scale)
        factor = total / 100.0 if percent else 1.0
        thresholds = [
            (float(t) * factor if _is_number(t) else 0.0) for t in scale["thresholds"]
        ]
        pass_grade = scale.get("pass_grade")
        max_points = scale.get("max_points")
        out = {
            "unit": DEFAULT_GRADE_UNIT if percent else (scale.get("unit") or DEFAULT_GRADE_UNIT),
            "thresholds": [_coerce_points(round(t, 6)) for t in thresholds],
            "rounding": scale.get("rounding") if scale.get("rounding") in ROUNDING_MODES else DEFAULT_ROUNDING,
            "pass_grade": pass_grade if isinstance(pass_grade, int) and not isinstance(pass_grade, bool) else DEFAULT_PASS_GRADE,
            "max_points": (
                _coerce_points(total)
                if percent or not _is_number(max_points)
                else _coerce_points(max_points)
            ),
            "source": "rubric",
            "source_unit": PERCENT_GRADE_UNIT if percent else (scale.get("unit") or DEFAULT_GRADE_UNIT),
        }
        if scale.get("preset") in GRADE_PRESET_NAMES:
            out["preset"] = scale["preset"]
        return out
    factor = total / 100.0
    return {
        "unit": DEFAULT_GRADE_UNIT,
        "thresholds": [_coerce_points(round(t * factor, 6)) for t in DEFAULT_GRADE_THRESHOLDS],
        "rounding": DEFAULT_ROUNDING,
        "pass_grade": DEFAULT_PASS_GRADE,
        "max_points": _coerce_points(total),
        "source": "default",
        "source_unit": PERCENT_GRADE_UNIT,
        "preset": DEFAULT_GRADE_PRESET,
    }


def _apply_rounding(points: float, rounding: str) -> float:
    if rounding == "floor":
        return float(math.floor(points))
    if rounding == "ceil":
        return float(math.ceil(points))
    if rounding == "nearest":
        # kaufmännisch: halves round away from zero
        return float(math.floor(points + 0.5))
    return points


def grade_from_points(
    points: Any, total_points: Any, scale: Any = None
) -> Tuple[int, bool]:
    """``(Notenpunkte 0..18, passed)`` for ``points`` on a rubric.

    Rounding applies first (``floor`` by default: 39.5 → 39), then the grade
    is the number of thresholds at or below the rounded points (capped at
    18); ``passed`` is ``grade >= pass_grade``. ``None``/NaN points → (0, False).
    """
    if not _is_number(points):
        return 0, False
    value = float(points)
    if not math.isfinite(value):
        return 0, False
    effective = effective_grade_scale(scale, total_points)
    value = _apply_rounding(max(0.0, value), effective["rounding"])
    thresholds = [float(t) for t in effective["thresholds"]]
    grade = min(GRADE_COUNT, bisect_right(thresholds, value))
    return grade, grade >= int(effective["pass_grade"])


def _scale_or_none(candidate: Any) -> Optional[Dict[str, Any]]:
    """A usable Notenschlüssel dict, or ``None``."""
    if isinstance(candidate, dict) and isinstance(candidate.get("thresholds"), list):
        return candidate
    return None


def resolve_grade_scale(project_config: Any, rubric: Any = None) -> Optional[Dict[str, Any]]:
    """The Notenschlüssel that governs a grading, in contract order.

    1. ``project_config["grade_scale"]`` — the EXAM's key (usually
       ``unit: "percent"``). Assessment policy belongs to the exam, so a key
       somebody chose wins over anything a single sheet carries. A key the
       platform wrote as the default (``grade_scale_is_default``) yields to
       the sheet's own key.
    2. ``rubric.grade_scale`` — a legacy / imported per-sheet key (absolute
       ``unit: "BE"`` points).
    3. ``None`` — the platform default (the ``standard`` preset scaled to
       the sheet total).

    ``project_config`` is the raw ``Project.evaluation_config`` document (or
    ``None``); ``rubric`` may be a ``TaskRubric`` row, any object with a
    ``grade_scale`` attribute, or a plain dict.
    """
    sheet_scale = None
    if rubric is not None:
        sheet_scale = _scale_or_none(
            rubric.get("grade_scale")
            if isinstance(rubric, dict)
            else getattr(rubric, "grade_scale", None)
        )
    if isinstance(project_config, dict):
        found = _scale_or_none(project_config.get("grade_scale"))
        if found is not None and not (grade_scale_is_default(found) and sheet_scale is not None):
            return found
    return sheet_scale


def grade_for_rubric(
    rubric: Any, points: Any, fallback_total: Any, project_config: Any = None
) -> Tuple[int, bool, str]:
    """``(grade, passed, scale_source)`` for a rubric row (or row-like object).

    The rubric's ``total_points`` wins over ``fallback_total`` (the judge's
    summed ``total_max``). ``scale_source`` says which step of
    ``resolve_grade_scale`` won: ``"project"`` (the exam's own
    Notenschlüssel), ``"rubric"`` (the sheet's) or ``"default"``.
    """
    total = _grading_total(rubric, fallback_total)
    scale = resolve_grade_scale(project_config, rubric)
    grade, passed = grade_from_points(points, total, scale)
    return grade, passed, _scale_source(project_config, scale, total)


def _grading_total(rubric: Any, fallback_total: Any) -> Any:
    total = getattr(rubric, "total_points", None)
    if not _is_number(total) or float(total) <= 0:
        return fallback_total
    return total


def _scale_source(project_config: Any, scale: Any, total: Any) -> str:
    project_scale = (
        _scale_or_none(project_config.get("grade_scale"))
        if isinstance(project_config, dict)
        else None
    )
    if project_scale is not None and scale is project_scale:
        return "project"
    return effective_grade_scale(scale, total)["source"]


def applied_grade_scale(
    rubric: Any, fallback_total: Any, project_config: Any = None
) -> Dict[str, Any]:
    """The key :func:`grade_for_rubric` applies for ``rubric``, as the
    complete table it grades with (:func:`effective_grade_scale`, projected
    onto the sheet total), with ``source`` the step of
    :func:`resolve_grade_scale` that won. A grading records it, so a replay
    can grade with exactly this key (:func:`grade_with_applied_scale`)."""
    total = _grading_total(rubric, fallback_total)
    scale = resolve_grade_scale(project_config, rubric)
    return {
        **effective_grade_scale(scale, total),
        "source": _scale_source(project_config, scale, total),
    }


def is_applied_grade_scale(value: Any) -> bool:
    """Whether ``value`` is a complete table of :func:`applied_grade_scale`."""
    if not isinstance(value, dict):
        return False
    thresholds = value.get("thresholds")
    pass_grade = value.get("pass_grade")
    return (
        isinstance(thresholds, list)
        and len(thresholds) == GRADE_COUNT
        and all(_is_number(t) for t in thresholds)
        and isinstance(pass_grade, int)
        and not isinstance(pass_grade, bool)
        and not is_percent_scale(value)
    )


def grade_with_applied_scale(points: Any, applied: Dict[str, Any]) -> Tuple[int, bool]:
    """``(grade, passed)`` for ``points`` with a recorded
    :func:`applied_grade_scale` table, whatever key applies today."""
    return grade_from_points(points, applied.get("max_points"), applied)


def grade_scale_sha256(applied: Any) -> str:
    """sha256 of the canonical JSON of a recorded key table."""
    import hashlib
    import json

    encoded = json.dumps(applied, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
