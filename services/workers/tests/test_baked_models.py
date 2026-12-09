"""Every pinned checkpoint the metrics load is baked into the workers image.

Pods run with HF_HUB_OFFLINE=1, so a revision constant that changes in
ml_evaluation/backends without the matching download in Dockerfile.base, or a
download whose file filter misses the weights, fails only at evaluation time
on the deployed image. The tests run in the image built FROM the base and
resolve each pinned (model, revision) from the local Hugging Face cache only.
"""

from pathlib import Path

import pytest
from huggingface_hub import snapshot_download

from ml_evaluation.backends import factcc_impl, moverscore_impl, qags_impl, summac_impl

PINNED = [
    (moverscore_impl.DEFAULT_MODEL, moverscore_impl.DEFAULT_REVISION),
    (factcc_impl.MODEL, factcc_impl.REVISION),
    (qags_impl.QG_MODEL, qags_impl.QG_REVISION),
    (qags_impl.QA_MODEL, qags_impl.QA_REVISION),
] + [
    (checkpoint, revision) for checkpoint, revision, _, _ in summac_impl.MODELS.values()
]

WEIGHTS_FILES = ("model.safetensors", "pytorch_model.bin")


@pytest.mark.parametrize("checkpoint,revision", PINNED)
def test_pinned_checkpoint_loads_offline(checkpoint, revision):
    snapshot = Path(
        snapshot_download(checkpoint, revision=revision, local_files_only=True)
    )
    assert (snapshot / "config.json").is_file()
    assert any((snapshot / name).is_file() for name in WEIGHTS_FILES)
