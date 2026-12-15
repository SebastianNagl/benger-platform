"""The AI judge never loads the penalty module.

Penalties (``shared/rubric_penalties.py``) are applied by people; the AI
judge neither sees nor applies them. The judge modules and the shared rubric
modules they grade with are pinned by content hash as a research instrument,
and that pin also checks every local module they import, so the penalty
module must stay outside their import closure: adding a penalty feature must
not change what a sheet without penalties is graded with.

Each check imports the module in a fresh interpreter (so nothing this test
session already imported counts) and asks whether ``rubric_penalties`` was
loaded along the way.
"""

import json
import os
import subprocess
import sys

import pytest

WORKERS_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHARED_ROOT = next(
    (
        path
        for path in (
            os.path.join(os.path.dirname(WORKERS_ROOT), "shared"),
            "/shared",
        )
        if os.path.isfile(os.path.join(path, "rubric_penalties.py"))
    ),
    None,
)

JUDGE_AND_INSTRUMENT_MODULES = (
    "rubric_structure",
    "task_rubric_resolution",
    "grade_scale_history",
    "ml_evaluation.base_evaluator",
    "ml_evaluation.llm_judge_prompts",
    "ml_evaluation.checklist_scoring",
    "ml_evaluation.llm_judge_evaluator",
    "evaluation.cell_evaluator",
)

_PROBE = """
import json, sys
import importlib
importlib.import_module(sys.argv[1])
print(json.dumps("rubric_penalties" in sys.modules))
"""


def _loads_penalties(module: str) -> bool:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([WORKERS_ROOT, SHARED_ROOT])
    result = subprocess.run(
        [sys.executable, "-c", _PROBE, module],
        cwd=WORKERS_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_the_probe_sees_the_penalty_module_when_it_is_imported():
    assert SHARED_ROOT is not None
    assert _loads_penalties("rubric_penalties") is True


@pytest.mark.parametrize("module", JUDGE_AND_INSTRUMENT_MODULES)
def test_the_judge_never_imports_the_penalty_module(module):
    assert _loads_penalties(module) is False
