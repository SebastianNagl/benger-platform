"""Every pinned checkpoint the metrics load is baked into the workers base.

Pods run with HF_HUB_OFFLINE=1, so a revision constant that changes in
ml_evaluation/backends without the matching snapshot_download in
Dockerfile.base fails only at evaluation time, on the deployed image. The
check reads the Dockerfile as text, so it needs neither the models nor the
network.
"""

import re
from pathlib import Path

import pytest
from ml_evaluation.backends import factcc_impl, moverscore_impl, qags_impl, summac_impl

DOCKERFILE_BASE = Path(__file__).resolve().parent.parent / "Dockerfile.base"

PINNED = [
    (moverscore_impl.DEFAULT_MODEL, moverscore_impl.DEFAULT_REVISION),
    (factcc_impl.MODEL, factcc_impl.REVISION),
    (qags_impl.QG_MODEL, qags_impl.QG_REVISION),
    (qags_impl.QA_MODEL, qags_impl.QA_REVISION),
] + [
    (checkpoint, revision) for checkpoint, revision, _, _ in summac_impl.MODELS.values()
]


def baked_snapshots():
    text = DOCKERFILE_BASE.read_text(encoding="utf-8")
    return re.findall(r"snapshot_download\('([^']+)', revision='([0-9a-f]{40})'", text)


@pytest.mark.parametrize("checkpoint,revision", PINNED)
def test_pinned_checkpoint_is_baked(checkpoint, revision):
    assert (checkpoint, revision) in baked_snapshots()


def test_base_bakes_only_pinned_checkpoints():
    baked = baked_snapshots()
    assert len(baked) == len(set(baked))
    assert set(baked) == set(PINNED)
