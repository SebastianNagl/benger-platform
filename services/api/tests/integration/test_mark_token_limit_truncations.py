"""The command that flags stored generations cut off at ``max_tokens``.

Production stores 141 ``Qwen/Qwen3.5-122B-A10B`` cells (79 on ZJS
``lexam-open``, 62 on Grundprinzipien) and one ``claude-sonnet-4-6`` cell
whose output reached ``max_tokens`` under a normal-stop finish reason, so
``truncated`` stayed false. The command must flag exactly the rows whose
effective output reached the ``max_tokens`` in their ``response_metadata``
(``total_tokens - prompt_tokens`` for Gemini), in both stored shapes of the
metadata (the worker's JSON string and an object), never a format-retried
row (its usage sums two calls), change nothing else, write nothing in a dry
run and flag nothing on a second run.
"""

import json
import uuid

import pytest
from models import Generation, ResponseGeneration
from project_models import Project, Task
from scripts.mark_token_limit_truncations import find_candidates, main

QWEN = "Qwen/Qwen3.5-122B-A10B"
SONNET = "claude-sonnet-4-6"
GEMINI = "gemini-3.1-pro-preview"


def _uid() -> str:
    return str(uuid.uuid4())


def _usage(prompt, completion, total=None):
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": prompt + completion if total is None else total,
        "cost_usd": 0.0,
    }


# key: (project, model, structure, usage, metadata, stored as string, finish
# reason, truncated, retried, flagged by the command)
ROWS = {
    "qwen_stop_at_limit": ("zjs", QWEN, "lexam-open", _usage(1900, 16000), {"max_tokens": 16000}, True, "stop", False, False, True),
    "qwen_stop_at_limit_2": ("zjs", QWEN, "lexam-open", _usage(2100, 16000), {"max_tokens": 16000}, True, "stop", False, False, True),
    "qwen_binary_at_limit": ("gp", QWEN, "lexam-binary", _usage(400, 8000), {"max_tokens": 8000}, True, "stop", False, False, True),
    "qwen_object_metadata": ("gp", QWEN, "default", _usage(400, 8000), {"max_tokens": 8000}, False, "stop", False, False, True),
    "qwen_below_limit": ("zjs", QWEN, "lexam-open", _usage(1900, 15999), {"max_tokens": 16000}, True, "stop", False, False, False),
    "qwen_retried_summed": ("zjs", QWEN, "lexam-open", _usage(3800, 16500), {"max_tokens": 16000}, True, "stop", False, True, False),
    "qwen_already_truncated": ("zjs", QWEN, "lexam-open", _usage(1900, 16000), {"max_tokens": 16000}, True, "length", True, False, False),
    "sonnet_end_turn_at_limit": ("gp", SONNET, "default", _usage(500, 8000), {"max_tokens": 8000}, True, "end_turn", False, False, True),
    "gemini_thinking_at_limit": ("zjs", GEMINI, "fallloesung", _usage(2500, 318, 10500), {"max_tokens": 8000}, True, "STOP", False, False, True),
    "gemini_thinking_below": ("zjs", GEMINI, "fallloesung", _usage(2500, 318, 10496), {"max_tokens": 8000}, True, "STOP", False, False, False),
    "no_max_tokens": ("zjs", QWEN, "lexam-open", _usage(1900, 16000), {}, True, "stop", False, False, False),
}
FLAGGED = {key for key, row in ROWS.items() if row[-1]}


@pytest.fixture
def stored(test_db, test_users):
    admin = test_users[0]
    projects = {}
    for key, title in (("zjs", "ZJS Fälle"), ("gp", "Grundprinzipien")):
        project = Project(
            id=_uid(),
            title=f"{title} {_uid()[:8]}",
            label_config='<View><Text name="text" value="$text"/></View>',
            created_by=admin.id,
        )
        test_db.add(project)
        test_db.flush()
        task = Task(
            id=_uid(), project_id=project.id, inner_id=1, data={"text": "Fall"}, created_by=admin.id
        )
        test_db.add(task)
        projects[key] = (project, task)
    test_db.flush()

    ids = {}
    for key, (project_key, model, structure, usage, meta, as_string, reason, truncated, retried, _) in ROWS.items():
        project, task = projects[project_key]
        parent = ResponseGeneration(
            id=_uid(),
            project_id=project.id,
            task_id=task.id,
            model_id=model,
            structure_key=structure,
            status="completed",
            created_by=admin.id,
        )
        test_db.add(parent)
        test_db.flush()
        metadata = {
            **meta,
            "finish_reason": reason,
            "truncated": truncated,
            "system_prompt": "Du bist ein Jurist.\u0000",
        }
        generation = Generation(
            id=_uid(),
            generation_id=parent.id,
            task_id=task.id,
            model_id=model,
            case_data="{}",
            response_content="Thinking Process:\n\n1. **Analyze the Request:**",
            usage_stats=usage,
            response_metadata=json.dumps(metadata) if as_string else metadata,
            finish_reason=reason,
            truncated=truncated,
            retried=retried,
            status="completed",
        )
        test_db.add(generation)
        ids[key] = generation.id
    test_db.commit()
    return projects, ids


def _states(test_db, ids):
    test_db.expire_all()
    return {key: test_db.get(Generation, gid).truncated for key, gid in ids.items()}


def _metadata(test_db, ids):
    test_db.expire_all()
    return {key: test_db.get(Generation, gid).response_metadata for key, gid in ids.items()}


def test_finds_the_rows_at_the_limit(test_db, stored):
    _, ids = stored
    mine = {gid: key for key, gid in ids.items()}
    found = {mine[c.id]: c for c in find_candidates(test_db) if c.id in mine}
    # The retried row is found but reported, never flagged (see main).
    assert set(found) == FLAGGED | {"qwen_retried_summed"}
    assert found["gemini_thinking_at_limit"].output_tokens == 8000
    assert found["qwen_retried_summed"].retried is True
    assert found["qwen_stop_at_limit"].structure_key == "lexam-open"


def test_dry_run_reports_counts_and_writes_nothing(test_db, stored, capsys):
    projects, ids = stored
    before = _states(test_db, ids)
    assert main([], db=test_db) == 0
    assert _states(test_db, ids) == before

    out = capsys.readouterr().out
    assert "DRY RUN" in out
    zjs = f"{projects['zjs'][0].title} ({projects['zjs'][0].id})"
    gp = f"{projects['gp'][0].title} ({projects['gp'][0].id})"
    assert f"     2  {zjs} | {QWEN} | lexam-open" in out
    assert f"     1  {gp} | {QWEN} | lexam-binary" in out
    assert f"     1  {gp} | {QWEN} | default" in out
    assert f"     1  {gp} | {SONNET} | default" in out
    assert f"     1  {zjs} | {GEMINI} | fallloesung" in out
    assert ids["qwen_retried_summed"] in out
    assert "flagged truncated" not in out


def test_apply_flags_only_those_rows_once(test_db, stored, capsys):
    _, ids = stored
    metadata_before = _metadata(test_db, ids)

    assert main(["--apply"], db=test_db) == 0
    after = _states(test_db, ids)
    assert after == {
        key: (key in FLAGGED or key == "qwen_already_truncated") for key in ids
    }
    # Only the column changes: the stored metadata keeps the provider's verdict.
    assert _metadata(test_db, ids) == metadata_before
    capsys.readouterr()

    assert main(["--apply"], db=test_db) == 0
    assert _states(test_db, ids) == after
    out = capsys.readouterr().out
    assert "flagged truncated: 0" in out
    assert not any(ids[key] in out for key in FLAGGED)
