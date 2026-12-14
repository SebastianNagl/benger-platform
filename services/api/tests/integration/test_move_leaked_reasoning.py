"""The command that moves reasoning leaked into stored answers to the reasoning.

Production stores 17 ZJS Fälle answers (3 Bienenelfe-Mini, 14
Bienenelfe-1.1) whose ``response_content`` starts with the tail of the
reasoning, then a stray ``</think>``, then the real answer. The command must
list exactly the rows with a ``</think>`` before any ``<think>``, write
nothing in a dry run, and on ``--apply`` save the rows as stored, then move
the leaked part to ``reasoning`` (also out of the free-text answer in
``parsed_annotation``) and record the move in ``response_metadata`` in its
stored shape, change no other row, and find nothing on a second run. A
row with nothing after the stray tag (the answer is only reasoning, which a
new generation rejects as an empty answer) is listed for review and never
changed. The saved file puts every row back as it was.
"""

import json
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
from models import Generation, LLMModel, ResponseGeneration
from project_models import Project, Task
from scripts.move_leaked_reasoning import _set_time_limits, find_candidates, main
from sqlalchemy import text

MINI = f"custom-{uuid.uuid4()}"
V11 = f"custom-{uuid.uuid4()}"
QWEN = "Qwen/Qwen3.5-122B-A10B"

HEAD = "Okay, ich soll den Fall lösen. Zuerst prüfe ich § 823 Abs. 1 BGB."
TAIL = (
    "Die Rechtswidrigkeit ist indiziert. A handelte fahrlässig, § 276 Abs. 2 BGB. "
    "Jetzt schreibe ich das Gutachten.\n"
)
ANSWER = (
    "# Lösung\n\nB könnte gegen A einen Anspruch aus § 823 Abs. 1 BGB haben.\n\n"
    "Ergebnis: Der Anspruch besteht."
)
LEAKED = TAIL + "</think>"
LEAK = LEAKED + "\n\n" + ANSWER


def _uid() -> str:
    return str(uuid.uuid4())


def _free_text(content):
    """The worker's parsed_annotation of an unstructured answer."""
    return [
        {"from_name": "__response__", "type": "textarea", "value": {"text": [content.strip()]}}
    ]


# key: (project, model, structure, response_content, reasoning,
# parsed_annotation, metadata stored as string, listed by the command)
ROWS = {
    "v11_leak": ("zjs", V11, "fallloesung", LEAK, HEAD, _free_text(LEAK), True, True),
    "v11_leak_object_metadata": ("zjs", V11, "fallloesung", LEAK, HEAD, _free_text(LEAK), False, True),
    "mini_leak_no_reasoning": ("zjs", MINI, "fallloesung", HEAD + " " + LEAK, None, _free_text(HEAD + " " + LEAK), True, True),
    "mini_tag_only": ("zjs", MINI, "fallloesung", "</think>\n\n" + ANSWER, HEAD, None, True, True),
    "v11_leak_fields_without_tag": (
        "gp", V11, "default", TAIL + '</think>\n{"kurzantwort": "Ja"}', HEAD,
        [{"from_name": "kurzantwort", "type": "choices", "value": {"choices": ["Ja"]}}], True, True,
    ),
    "v11_clean": ("zjs", V11, "fallloesung", ANSWER, HEAD, _free_text(ANSWER), True, False),
    "balanced_pair": ("zjs", V11, "fallloesung", "<think>" + LEAK, None, None, True, False),
    "pair_then_stray": ("zjs", V11, "fallloesung", "<think>a</think>b</think>" + ANSWER, None, None, True, False),
    "qwen_unclosed": ("zjs", QWEN, "lexam-open", "<think>" + HEAD + " " + TAIL, None, None, True, False),
    "v11_only_reasoning": ("zjs", V11, "fallloesung", HEAD + " " + LEAKED, None, _free_text(HEAD + " " + LEAKED), True, True),
}
LISTED = {key for key, row in ROWS.items() if row[-1]}
ONLY_REASONING = {"v11_only_reasoning"}
MOVED = LISTED - ONLY_REASONING


@pytest.fixture
def stored(test_db, test_users):
    admin = test_users[0]
    for model_id, name in ((MINI, "Bienenelfe-Mini"), (V11, "Bienenelfe-1.1")):
        test_db.add(
            LLMModel(
                id=model_id,
                name=name,
                provider="custom",
                model_type="chat",
                capabilities=["text"],
                base_url="https://bienenelfe.example.org/v1",
                endpoint_model_name=name.lower(),
                is_active=True,
                created_at=datetime.now(timezone.utc),
            )
        )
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
    for key, (project_key, model, structure, content, reasoning, parsed, as_string, _) in ROWS.items():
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
            "finish_reason": "stop",
            "max_tokens": 64000,
            "system_prompt": "Du bist ein Jurist.\u0000",
        }
        generation = Generation(
            id=_uid(),
            generation_id=parent.id,
            task_id=task.id,
            model_id=model,
            case_data="{}",
            response_content=content,
            reasoning=reasoning,
            parsed_annotation=parsed,
            response_metadata=json.dumps(metadata) if as_string else metadata,
            finish_reason="stop",
            status="completed",
        )
        test_db.add(generation)
        ids[key] = generation.id
    test_db.commit()
    return projects, ids


def _fields(test_db, ids):
    test_db.expire_all()
    out = {}
    for key, gid in ids.items():
        g = test_db.get(Generation, gid)
        out[key] = {
            "response_content": g.response_content,
            "reasoning": g.reasoning,
            "parsed_annotation": g.parsed_annotation,
            "response_metadata": g.response_metadata,
        }
    return out


def _metadata(fields):
    meta = fields["response_metadata"]
    return json.loads(meta) if isinstance(meta, str) else meta


def test_finds_the_rows_with_a_stray_closing_tag(test_db, stored):
    _, ids = stored
    mine = {gid: key for key, gid in ids.items()}
    found = {mine[c.id]: c for c in find_candidates(test_db) if c.id in mine}
    assert set(found) == LISTED
    assert found["v11_leak"].leaked == LEAKED
    assert found["v11_leak"].answer == ANSWER
    assert found["v11_leak"].model == f"Bienenelfe-1.1 ({V11})"
    assert found["mini_tag_only"].leaked == "</think>"
    assert found["v11_only_reasoning"].answer == ""


def test_sets_its_own_time_limits(test_db):
    _set_time_limits(test_db)
    assert test_db.execute(text("SHOW statement_timeout")).scalar() == "30min"
    assert test_db.execute(text("SHOW idle_in_transaction_session_timeout")).scalar() == "30min"
    test_db.rollback()


def test_dry_run_reports_counts_and_writes_nothing(test_db, stored, capsys, tmp_path):
    projects, ids = stored
    before = _fields(test_db, ids)
    assert main(["--backup-file", str(tmp_path / "b.json")], db=test_db) == 0
    assert _fields(test_db, ids) == before
    assert not (tmp_path / "b.json").exists()

    out = capsys.readouterr().out
    assert "DRY RUN" in out
    zjs = f"{projects['zjs'][0].title} ({projects['zjs'][0].id})"
    gp = f"{projects['gp'][0].title} ({projects['gp'][0].id})"
    assert f"     2  {zjs} | Bienenelfe-1.1 ({V11}) | fallloesung" in out
    assert f"     2  {zjs} | Bienenelfe-Mini ({MINI}) | fallloesung" in out
    assert f"     1  {gp} | Bienenelfe-1.1 ({V11}) | default" in out
    assert f"{ids['v11_leak']} | Bienenelfe-1.1 ({V11}) | {len(LEAKED)} of {len(LEAK)}" in out
    review = out.split("left for review:")[1]
    assert f"{ids['v11_only_reasoning']} | Bienenelfe-1.1 ({V11})" in review
    assert ids["v11_leak"] not in review
    assert "moved leaked reasoning" not in out


def test_apply_moves_the_leak_saves_the_before_state_and_restores(test_db, stored, capsys, tmp_path):
    _, ids = stored
    before = _fields(test_db, ids)
    backup = tmp_path / "before.json"

    assert main(["--apply", "--backup-file", str(backup)], db=test_db) == 0
    after = _fields(test_db, ids)
    out = capsys.readouterr().out
    assert f"before-state of {len(MOVED)} rows saved to {backup}" in out
    assert f"moved leaked reasoning: {len(MOVED)}" in out
    assert f"left for review: 1\n  {ids['v11_only_reasoning']}" in out

    # Unlisted rows and answers that are only reasoning are untouched.
    for key in set(ids) - MOVED:
        assert after[key] == before[key], key

    v11 = after["v11_leak"]
    assert v11["response_content"] == ANSWER
    assert v11["reasoning"] == HEAD + "\n\n" + LEAKED.strip()
    assert v11["parsed_annotation"] == _free_text(ANSWER)
    assert isinstance(v11["response_metadata"], str)  # stored shape kept
    meta = _metadata(v11)
    assert meta["leaked_reasoning_moved"] is True
    assert meta["leaked_reasoning_chars"] == len(LEAKED)
    assert meta["leaked_reasoning_backfilled_at"]
    assert meta["system_prompt"] == "Du bist ein Jurist.\u0000"

    obj = after["v11_leak_object_metadata"]
    assert isinstance(obj["response_metadata"], dict)
    assert obj["response_metadata"]["leaked_reasoning_moved"] is True

    mini = after["mini_leak_no_reasoning"]
    assert mini["response_content"] == ANSWER
    assert mini["reasoning"] == (HEAD + " " + LEAKED).strip()
    assert mini["parsed_annotation"] == _free_text(ANSWER)

    tag_only = after["mini_tag_only"]
    assert tag_only["response_content"] == ANSWER
    assert tag_only["reasoning"] == HEAD + "\n\n</think>"
    assert tag_only["parsed_annotation"] is None

    fields = after["v11_leak_fields_without_tag"]
    assert fields["response_content"] == '{"kurzantwort": "Ja"}'
    assert fields["parsed_annotation"] == before["v11_leak_fields_without_tag"]["parsed_annotation"]

    # The backup holds the listed rows exactly as they were stored.
    saved = json.loads(backup.read_text(encoding="utf-8"))
    by_id = {row["id"]: row for row in saved["rows"]}
    assert set(by_id) == {ids[key] for key in MOVED}
    for key in MOVED:
        row = by_id[ids[key]]
        assert {f: row[f] for f in before[key]} == before[key], key

    # A second run finds nothing left to move.
    assert main(["--apply", "--backup-file", str(tmp_path / "again.json")], db=test_db) == 0
    assert _fields(test_db, ids) == after
    assert "moved leaked reasoning: 0" in capsys.readouterr().out
    assert not (tmp_path / "again.json").exists()

    # Restore: a dry run first, then every row back as stored.
    assert main(["--restore", str(backup)], db=test_db) == 0
    assert _fields(test_db, ids) == after
    assert main(["--restore", str(backup), "--apply"], db=test_db) == 0
    assert _fields(test_db, ids) == before
    assert f"restored: {len(MOVED)}" in capsys.readouterr().out


def test_apply_changes_nothing_when_the_backup_cannot_be_written(test_db, stored, capsys, tmp_path):
    _, ids = stored
    before = _fields(test_db, ids)
    existing = tmp_path / "exists.json"
    existing.write_text("{}")
    assert main(["--apply", "--backup-file", str(existing)], db=test_db) == 2
    assert _fields(test_db, ids) == before
    assert existing.read_text() == "{}"
    assert "ERROR" in capsys.readouterr().out



def test_runs_as_its_own_process():
    """The documented command runs the file alone, without the test suite's
    imports. Writing a row resolves every foreign key of ``generations``
    (``tasks``, ``response_generations``, ...), which fails unless the
    script registered those tables; checked in a fresh interpreter."""
    api_root = Path(__file__).resolve().parents[2]
    check = (
        "from scripts.move_leaked_reasoning import _bootstrap_path, _generation_model\n"
        "_bootstrap_path()\n"
        "Generation = _generation_model()\n"
        "print(sorted(fk.column.table.name for fk in Generation.__table__.foreign_keys))\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", check],
        cwd=api_root,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "'tasks'" in result.stdout.splitlines()[-1]
