"""Which code graded a judge row.

A judge row already keeps the prompts it sent verbatim
(``judge_prompts_used``). The points, though, are set by code after the
judge answered: the evidence check zeroes steps whose quote is not in the
answer, the checklist scoring turns requirement states into points, and the
evaluator clamps and sums. :func:`grading_code` names that code for every
row: the deployed image tag (``BENGER_APP_VERSION``, see
``shared/app_version.py``) and a SHA-256 of each module that decides points,
so two rows graded by different verifier versions can be told apart even
where the tag is missing (tests, local runs) or a hotfix replaced a file.
"""

from __future__ import annotations

import functools
import hashlib
from pathlib import Path
from typing import Any, Dict, Optional

# The modules of this package whose code changes points after the judge
# answered.
SCORING_MODULES = ("evidence_check", "checklist_scoring", "llm_judge_evaluator")


@functools.lru_cache(maxsize=None)
def module_sha256(name: str) -> Optional[str]:
    """SHA-256 of ``ml_evaluation/<name>.py`` as deployed, or None when the
    file cannot be read. The file does not change while a worker runs, so
    the hash is computed once per process."""
    try:
        return hashlib.sha256(Path(__file__).with_name(f"{name}.py").read_bytes()).hexdigest()
    except OSError:
        return None


def grading_code() -> Dict[str, Any]:
    """``{"app_version": <image tag or None>, "<module>_sha256": ...}`` for
    :data:`SCORING_MODULES`."""
    try:
        from app_version import app_version
    except ImportError:  # pragma: no cover - shared package not importable
        version = None
    else:
        version = app_version()
    return {"app_version": version, **{f"{name}_sha256": module_sha256(name) for name in SCORING_MODULES}}
