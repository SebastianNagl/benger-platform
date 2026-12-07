"""Development-only oracle run; original moverscore is never a runtime dependency.

Usage and exact dependency/model download commands: docs/development/moverscore.md.
Runs the unmodified upstream algorithm on CPU and independent old BERT encoders,
then saves reference scores plus frozen contextual states for offline CI.
"""

import argparse
import hashlib
import importlib.util
import json
import os
import sys
from pathlib import Path

import numpy as np
import torch


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--reference-source", type=Path, required=True)
    parser.add_argument("--mnli-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[2]
    sys.path[:0] = [str(root), str(root.parent / "shared")]
    os.environ["MOVERSCORE"] = str(args.mnli_dir)
    os.environ["BENGER_MOVERSCORE_MNLI_PATH"] = str(args.mnli_dir)
    # The upstream loader uses the presence of the archive as a download flag.
    # Assets were explicitly provisioned by this development-only command.
    (args.mnli_dir / "MNLI_BERT.zip").touch(exist_ok=True)
    torch.set_num_threads(4)
    np.float = float  # numpy 2 compatibility of the independent reference
    original_to = torch.nn.Module.to
    torch.nn.Module.to = lambda self, *a, **kw: original_to(self, "cpu")
    try:
        spec = importlib.util.spec_from_file_location(
            "original_moverscore", args.reference_source
        )
        reference = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = reference
        spec.loader.exec_module(reference)
    finally:
        torch.nn.Module.to = original_to
    reference.device = "cpu"
    reference.tokenizer.model_max_length = 512

    from ml_evaluation.backends.moverscore_impl import (
        REFERENCE_COMMIT,
        MoverScoreComputer,
    )
    from pytorch_pretrained_bert import BertModel, BertTokenizer
    from pytorch_pretrained_bert.modeling import BertConfig

    datasets = [
        (
            "english_mnli_bert",
            "authors-mnli-bert",
            [
                "The court dismissed the claim.",
                "The tenant paid the rent.",
                "The unconstitutionality of the statute was established.",
            ],
            [
                "The judge rejected the lawsuit.",
                "The landlord received no payment.",
                "The statute is constitutional.",
            ],
        ),
        # Umlauts exercise the reference's lowercasing and accent stripping.
        (
            "german_multilingual_bert",
            "bert-base-multilingual-uncased",
            [
                "Das Gericht wies die Klage ab.",
                "Der Mieter zahlte die Miete.",
                "Die Polizei durchsucht die Wohnung.",
                "Der Käufer schuldet gemäß § 433 BGB den Kaufpreis.",
            ],
            [
                "Der Richter lehnte die Klage ab.",
                "Der Vermieter erhielt kein Geld.",
                "Die Polizei darf die Wohnung nicht durchsuchen.",
                "Nach § 433 BGB muss der Käufer zahlen.",
            ],
        ),
    ]
    args.output_dir.mkdir(parents=True, exist_ok=True)
    report = {
        "reference_commit": REFERENCE_COMMIT,
        "reference_source_sha256": hashlib.sha256(
            args.reference_source.read_bytes()
        ).hexdigest(),
        "tolerance": 0.000002,
        "datasets": [],
    }
    for name, model_name, refs, hyps in datasets:
        computer = MoverScoreComputer(model_name)
        computer._load()
        if model_name != "authors-mnli-bert":
            # Run multilingual weights through the original 0.6.2 BERT engine,
            # not through the new encoder. The upstream pooling/IDF/transport
            # functions remain untouched.
            from huggingface_hub import snapshot_download

            directory = Path(
                snapshot_download(
                    model_name, revision=computer.revision, local_files_only=True
                )
            )
            config = BertConfig(str(directory / "config.json"))
            old_model = BertModel(config).eval()
            old_model.load_state_dict(computer._model.state_dict(), strict=True)
            reference.model = old_model
            reference.tokenizer = BertTokenizer(
                str(directory / "vocab.txt"), do_lower_case=True
            )
            reference.tokenizer.model_max_length = 512
        idf_ref = reference.get_idf_dict(refs, nthreads=1)
        idf_hyp = reference.get_idf_dict(hyps, nthreads=1)
        cases = []
        for n, remove, stops in [
            (1, True, []),
            (2, True, []),
            (1, False, []),
            (2, False, ["the", "die"]),
        ]:
            expected = reference.word_mover_score(
                refs,
                hyps,
                idf_ref,
                idf_hyp,
                n_gram=n,
                remove_subwords=remove,
                stop_words=stops,
                device="cpu",
            )
            actual = computer.compute_moverscore(
                refs, hyps, n_gram=n, remove_subwords=remove, stop_words=stops
            )
            delta = float(np.max(np.abs(np.array(expected) - actual)))
            print(name, n, remove, "max_abs_error", delta, flush=True)
            if delta > report["tolerance"]:
                raise AssertionError((expected, actual))
            cases.append(
                {
                    "n_gram": n,
                    "remove_subwords": remove,
                    "stop_words": stops,
                    "expected": expected,
                    "live_implementation": actual,
                    "max_abs_error": delta,
                }
            )
        # Freeze the external transformer boundary. CI still executes IDF,
        # layer aggregation, filtering, n-grams, normalization and real POT.
        arrays, texts = {}, []
        for i, text in enumerate(refs + hyps):
            tokens = computer._tokens(text)
            ids = computer._tokenizer.convert_tokens_to_ids(tokens)
            with torch.no_grad():
                states = computer._model(
                    torch.tensor([ids]), output_hidden_states=True
                ).hidden_states[-5:]
            arrays[f"states_{i}"] = torch.stack(states)[:, 0].numpy()
            texts.append({"text": text, "tokens": tokens, "ids": ids})
        np.savez_compressed(args.output_dir / f"{name}.npz", **arrays)
        report["datasets"].append(
            {
                "name": name,
                "model_name": model_name,
                "revision": computer.revision,
                "references": refs,
                "hypotheses": hyps,
                "texts": texts,
                "cases": cases,
                "checkpoint_sha256": (
                    hashlib.sha256(
                        (args.mnli_dir / "pytorch_model.bin").read_bytes()
                    ).hexdigest()
                    if model_name == "authors-mnli-bert"
                    else None
                ),
            }
        )
    (args.output_dir / "scores.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    )


if __name__ == "__main__":
    main()
