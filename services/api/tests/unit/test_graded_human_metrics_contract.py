"""The shared contract of graded human methods matches the backend list.

services/shared/contracts/human_graded_metrics/graded.json lists the
human-graded methods whose grades are scores (HUMAN_GRADED_METRICS minus
FEEDBACK_ONLY_HUMAN_METRICS); the frontend mirrors it in
src/lib/evaluation/humanGradedMetrics.ts, and its test keeps that copy equal
to the same file.
"""

import json
from pathlib import Path

from human_graded_metrics import FEEDBACK_ONLY_HUMAN_METRICS, HUMAN_GRADED_METRICS


def _contract() -> Path:
    """services/shared/... in a checkout, /shared/... in the Docker test
    runner (which mounts services/shared at /shared)."""
    parents = Path(__file__).resolve().parents
    candidates = [parents[3] / "shared"] if len(parents) > 3 else []
    candidates.append(Path("/shared"))
    for shared in candidates:
        file = shared / "contracts" / "human_graded_metrics" / "graded.json"
        if file.is_file():
            return file
    raise AssertionError("graded human metrics contract not found: mount services/shared at /shared")


def test_contract_lists_the_graded_human_methods():
    metrics = json.loads(_contract().read_text(encoding="utf-8"))["metrics"]
    assert len(metrics) == len(set(metrics))
    assert set(metrics) == HUMAN_GRADED_METRICS - FEEDBACK_ONLY_HUMAN_METRICS
    assert "korrektur_peer" not in metrics
    assert "korrektur_classic" not in metrics
