"""Where a task keeps its case facts (the Sachverhalt) for an LLM judge.

Projects name the field that holds the facts differently: the exam corpora
use ``sachverhalt``, ZJS Fälle uses ``Aufgabe``, imported datasets use
``text`` or ``input``. A judge that looked under one fixed key graded ZJS
Fälle answers without the facts ("(Kein Sachverhalt angegeben)"). Every judge
lane resolves the facts through :func:`resolve_case_facts`, in this order:

1. the evaluation config's explicit ``metric_parameters.facts_field``;
2. the field the project's generation prompt fills in (``$Aufgabe``), so
   the judge sees the case the model was asked about; when the prompt reads
   several (``$lexam_course`` next to ``$Aufgabe``), the one named most like
   facts (:data:`FACTS_PRIORITY`: the fallback keys in their order, then
   the other facts-like names, question names such as ``frage`` last);
3. the first of :data:`FALLBACK_FACTS_KEYS` the task carries;
4. the longest field the generation prompt reads.

Keys are matched case-insensitively. The exam parts that the judge receives
as their own blocks (:data:`SEPARATE_CASE_KEYS`) never count as the facts.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional

# metric_parameters key of the explicit setting.
FACTS_FIELD_PARAM = "facts_field"

# Tried in this order when neither the config nor the generation prompt
# names a field that carries text.
FALLBACK_FACTS_KEYS = ("sachverhalt", "aufgabe", "text", "input")

# Task-data keys that look like case facts. A judge that reads the facts but
# resolves none while the task carries one of these is graded without the
# case (the ZJS Fälle failure); see :func:`missing_facts_fields`.
FACTS_PRIORITY = FALLBACK_FACTS_KEYS + (
    "aufgabenstellung",
    "angabe",
    "fall",
    "case",
    "case_text",
    "facts",
    "frage",
    "question",
)
FACTS_LIKE_KEYS = frozenset(FACTS_PRIORITY)

# ``EvaluationRun.eval_metadata`` counter of gradings whose judge saw no
# facts although the task carried a facts-like field.
GRADINGS_WITHOUT_FACTS_KEY = "gradings_without_facts"

# Case-side exam parts the judge context renders as their own labeled
# blocks (and the grading hints, which are reference material).
SEPARATE_CASE_KEYS = frozenset({"bearbeitervermerk", "zusatzmaterial", "korrekturhinweise"})

_PATH_PART = re.compile(r"([^.\[\]]+)|\[(\d+)\]")

# A ``$field`` / ``$parent.child`` / ``$items[0]`` reference in a generation
# prompt (``GenerationStructureParser.VARIABLE_PATTERN``).
PROMPT_VARIABLE_PATTERN = re.compile(
    r"\$([a-zA-Z_][a-zA-Z0-9_]*(?:\.[a-zA-Z_][a-zA-Z0-9_]*)*(?:\[\d+\])?)"
)

# Fields that are never sent to an LLM in a generation prompt
# (``GenerationStructureParser.SENSITIVE_FIELDS``): reference answers and
# annotations, plus the German exam corpora's reference material (the
# Musterlösung in every spelling, the Lösung, the rubric and the grader's
# Korrekturhinweise). The Bearbeitervermerk is deliberately NOT listed: it
# is the examinee's instruction (the Angabe tag renders it to the
# candidate), so the benchmarked model must see it like a student does.
SENSITIVE_PROMPT_FIELDS = frozenset({
    "annotations",
    "annotation",
    "reference_answer",
    "reference",
    "ground_truth",
    "correct_answer",
    "expected_output",
    "label",
    "labels",
    "gold_standard",
    "binary_solution",
    "reasoning",
    "answer",
    "solution",
    "musterloesung",
    "musterlösung",
    "loesung",
    "lösung",
    "rubric",
    "korrekturhinweise",
    "korrektur",
})


def _get_key(data: Any, key: str) -> Any:
    """``data[key]``, matching the key case-insensitively (exact wins)."""
    if not isinstance(data, dict):
        return None
    if key in data:
        return data[key]
    lower = key.lower()
    for candidate, value in data.items():
        if isinstance(candidate, str) and candidate.lower() == lower:
            return value
    return None


def _lookup(data: Any, path: str) -> Any:
    """The value at ``path`` (``Aufgabe``, ``case.text``, ``parts[0]``)."""
    if not path:
        return None
    direct = _get_key(data, path)
    if direct is not None or ("." not in path and "[" not in path):
        return direct
    current = data
    for name, index in _PATH_PART.findall(path):
        if name:
            current = _get_key(current, name)
        elif isinstance(current, list) and int(index) < len(current):
            current = current[int(index)]
        else:
            return None
        if current is None:
            return None
    return current


def _text(value: Any) -> str:
    return str(value) if value else ""


def _root_key(path: str) -> str:
    return re.split(r"[.\[]", path, maxsplit=1)[0].lower()


def _leaf_key(path: str) -> str:
    names = [name for name, _ in _PATH_PART.findall(path) if name]
    return names[-1].lower() if names else ""


def is_sensitive_path(path: str) -> bool:
    """Whether any segment of a ``$``-reference path (``a.b[0]``) names a
    sensitive field."""
    parts = re.split(r"[.\[]", path)
    return any(part.rstrip("]").lower() in SENSITIVE_PROMPT_FIELDS for part in parts)


def prompt_referenced_paths(structure: Dict[str, Any]) -> List[str]:
    """Every task-data path the prompts of ``structure`` reference, in
    order of appearance and without duplicates: whole-string ``$field``
    prompts, the ``fields`` mappings of template prompts, inline ``$field``
    references in literal prompts, and ``context_fields``.
    """
    paths: List[str] = []
    for key in ("system_prompt", "instruction_prompt"):
        config = structure.get(key)
        if isinstance(config, str):
            if config.startswith("$"):
                paths.append(config[1:])
            else:
                paths.extend(m.group(1) for m in PROMPT_VARIABLE_PATTERN.finditer(config))
        elif isinstance(config, dict):
            fields = config.get("fields")
            if isinstance(fields, dict):
                for field_ref in fields.values():
                    if isinstance(field_ref, str) and field_ref.startswith("$"):
                        paths.append(field_ref[1:])
    context_fields = structure.get("context_fields")
    if isinstance(context_fields, list):
        for field_ref in context_fields:
            if isinstance(field_ref, str) and field_ref.startswith("$"):
                paths.append(field_ref[1:])
    return list(dict.fromkeys(paths))


def prompt_facts_paths(generation_config: Any, structure_key: Optional[str] = None) -> List[str]:
    """The task-data paths the project's generation prompts read, for the
    default of :func:`resolve_case_facts`.

    ``structure_key`` names the prompt structure that produced the graded
    answer; without one (a human answer) or when that structure is gone,
    every structure counts. Sensitive paths are left out.
    """
    structures = generation_config.get("prompt_structures") if isinstance(generation_config, dict) else None
    if not isinstance(structures, dict):
        return []
    if structure_key in structures:
        chosen = [structures[structure_key]]
    else:
        chosen = list(structures.values())
    paths: List[str] = []
    for structure in chosen:
        if isinstance(structure, dict):
            paths.extend(prompt_referenced_paths(structure))
    return [p for p in dict.fromkeys(paths) if not is_sensitive_path(p)]


def configured_facts_field(metric_parameters: Any) -> Optional[str]:
    """The config's explicit facts field, or ``None`` when it is not set."""
    if not isinstance(metric_parameters, dict):
        return None
    value = metric_parameters.get(FACTS_FIELD_PARAM)
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def resolve_case_facts(
    task_data: Any,
    *,
    facts_field: Optional[str] = None,
    prompt_paths: Iterable[str] = (),
) -> str:
    """The case facts of ``task_data`` as the judge should see them.

    ``facts_field`` is the config's explicit setting, ``prompt_paths`` the
    task-data paths the project's generation prompt reads (sensitive paths
    already removed by the caller). Returns ``""`` when nothing matches. The
    text is returned unchanged: highlight spans anchor to its offsets.
    """
    data = task_data if isinstance(task_data, dict) else {}
    if facts_field:
        text = _text(_lookup(data, facts_field))
        if text.strip():
            return text
    candidates = []
    for path in prompt_paths or ():
        if not isinstance(path, str) or _root_key(path) in SEPARATE_CASE_KEYS:
            continue
        text = _text(_lookup(data, path))
        if text.strip():
            candidates.append((path, text))
    named = [
        (FACTS_PRIORITY.index(_leaf_key(path)), text)
        for path, text in candidates
        if _leaf_key(path) in FACTS_LIKE_KEYS
    ]
    if named:
        return min(named, key=lambda candidate: candidate[0])[1]
    for key in FALLBACK_FACTS_KEYS:
        text = _text(_get_key(data, key))
        if text.strip():
            return text
    if candidates:
        return max(candidates, key=lambda candidate: len(candidate[1]))[1]
    return ""


def facts_like_fields(task_data: Any) -> List[str]:
    """The task's non-empty fields named like case facts (FACTS_LIKE_KEYS),
    in their own spelling."""
    if not isinstance(task_data, dict):
        return []
    return [
        key
        for key, value in task_data.items()
        if isinstance(key, str) and key.lower() in FACTS_LIKE_KEYS and _text(value).strip()
    ]


def judge_uses_facts(config: Any) -> bool:
    """Whether the judge of an evaluation config shows the case facts: the
    Falllösung judge, every ``llm_judge_*`` on its built-in prompts (they
    fill ``{context}``), and a custom prompt template with ``{context}``.
    A template that maps its own fields (``{question}`` <- ``$Aufgabe``)
    does not read the facts slot."""
    if not isinstance(config, dict):
        return False
    metric = config.get("metric") or ""
    if metric == "llm_judge_falloesung":
        return True
    if not isinstance(metric, str) or not metric.startswith("llm_judge_"):
        return False
    params = config.get("metric_parameters")
    template = params.get("custom_prompt_template") if isinstance(params, dict) else None
    if isinstance(template, str) and template.strip():
        return "{context}" in template
    return True


def missing_facts_fields(task_data: Any, config: Any, prompt_paths: Iterable[str] = ()) -> List[str]:
    """The facts-like fields of ``task_data`` when the judge of ``config``
    would be graded without facts although the task has them; ``[]`` when
    the judge does not read facts or finds them."""
    if not judge_uses_facts(config):
        return []
    params = config.get("metric_parameters") if isinstance(config, dict) else None
    facts = resolve_case_facts(
        task_data, facts_field=configured_facts_field(params), prompt_paths=prompt_paths
    )
    if facts:
        return []
    return facts_like_fields(task_data)


def with_case_facts(task_data: Any, facts: str) -> Any:
    """``task_data`` with the resolved ``facts`` under ``sachverhalt``, the
    key the extension judges (Falllösung, feedback, Bewertungsbogen) read
    themselves. Unchanged without facts."""
    if not facts:
        return task_data
    data = task_data if isinstance(task_data, dict) else {}
    return {**data, "sachverhalt": facts}
