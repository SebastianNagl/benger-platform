# Semantic and factuality metrics

Platform results feed papers, so a metric must compute what its name and
citation claim. This page states the exact method, model and limits of
BERTScore and Semantic Similarity, the known problems of FactCC, QAGS and
Coherence, and how results computed before the fixes are kept.
MoverScore has its own page: [MoverScore](moverscore.md). Like MoverScore,
BERTScore and Semantic Similarity run in batch evaluation only, never in a
grading on submit (`metric_filters.BATCH_ONLY_METRICS`).

All three computed semantic metrics read the text exactly as it is stored.
Until core 2.119 `SampleEvaluator._normalize_value` lowercased every string
before BERTScore and Semantic Similarity saw it, although both models are
cased. Lowercasing German changes how every noun and abbreviation is split
into subword tokens, so the scores were systematically lower. On the German
pair below the stored BERTScore F1 was 0.304 instead of 0.377, and Semantic
Similarity was 0.653 instead of 0.804:

> Reference: "Der Käufer K hat gegen den Verkäufer V einen Anspruch auf
> Übergabe und Übereignung der Kaufsache gemäß § 433 Abs. 1 S. 1 BGB."
>
> Prediction: "K kann von V nach § 433 I 1 BGB verlangen, dass V ihm die
> Sache übergibt und das Eigentum daran verschafft."

The handlers of these metrics set `wants_raw_values`, and the evaluator passes
them the stored text on every dispatch route (`RAW_TEXT_METRICS`). The worker
test `tests/test_semantic_cased_metrics.py` runs both models on cased German
fixtures and compares every score with the reference implementation.

## BERTScore

`bertscore` is BERTScore as defined by Zhang et al. (2020), "BERTScore:
Evaluating Text Generation with BERT" (ICLR), computed by the authors'
`bert_score` package (`backends/bertscore_impl.py`). Each token of the
candidate is matched to its most similar reference token by cosine similarity
of contextual embeddings and the other way round, which gives precision,
recall and their harmonic mean F1. The stored value is F1.

| Choice | Default | Saved parameter |
| --- | --- | --- |
| Model | `bert-base-multilingual-cased` | `model_type` |
| Layer | 9, `bert_score`'s tuned layer for that model | `num_layers` |
| Baseline language | German Common Crawl baseline | `lang` |
| Baseline rescaling | always on: `(score - b) / (1 - b)` | fixed |
| IDF weighting | off; one sample is no reference corpus | fixed |

These defaults are `bert_score`'s own choice for German. The worker image
bakes only `bert-base-multilingual-cased` and runs offline, so another model
fails loudly rather than downloading. A model without a known default layer
needs `num_layers`. The worker keeps one `BERTScorer` per option set and
process, so the model is loaded once and not per sample.

Every result records `precision`, `recall`, `f1`, the `bert_score` hash (for
example `bert-base-multilingual-cased_L9_no-idf_version=0.3.12(hug_trans=4.57.6)-rescaled`),
the options above, the token counts of both texts and `truncated`. Papers
reporting BERTScore should quote the hash.

Limits:

- The model reads 512 subword tokens including the two special tokens,
  roughly 300-380 German words. A longer text is scored on its beginning only,
  and `truncated` is true. The conclusion of a long Gutachten is often past
  that point.
- Rescaled scores lie roughly between -4.2 and 1 for this baseline and are
  usually far below the raw cosine values. The UI shows them on the raw scale,
  and BERTScore has no pass threshold: its rows count toward neither passed
  nor failed samples.
- General multilingual BERT scores shared legal wording highly, so a negated
  conclusion can score higher than a correct paraphrase.

BERTScore runs only on PyTorch. ONNX Runtime has no faithful BERTScore path,
so a worker that prefers ONNX (ARM64 hosts, or `BENGER_USE_ONNX`) refuses with
an error unless `BENGER_USE_PYTORCH=1` is set. The former ONNX backend
computed the cosine of two pooled MiniLM sentence embeddings and reported it
as BERTScore; it was removed, and no other method is ever stored under the
name.

## Semantic Similarity

`semantic_similarity` is the cosine similarity of two sentence embeddings
from a Sentence-BERT model (Reimers and Gurevych, 2019, "Sentence-BERT:
Sentence Embeddings using Siamese BERT-Networks", EMNLP). The default model is
`paraphrase-multilingual-MiniLM-L12-v2`; the saved parameter `model` selects
another sentence-transformers model, one per model and worker process. The
cosine is stored as computed, between -1 and 1, and shown as a plain number
rather than a percentage. The pass threshold of 0.7 applies as before; in the
row's 0-1 confidence average a negative cosine counts as 0.

The default model reads 128 tokens, roughly 70-90 German words, and ignores
everything after them. Every result records `model`, `backend` (`pytorch`, or
`onnx` for the same model on ONNX Runtime), `max_seq_length`, the token
counts of both texts and `truncated`. For long answers the score describes the
opening only; prefer BERTScore or MoverScore there and report the truncation.

## Known problems: FactCC, QAGS and Coherence

An audit compared each implementation with its paper and reference code and
found that these three do not yet compute what their names and citations
claim:

- FactCC (Kryściński et al., 2020) runs an entailment-only SummaC variant by
  default, with English models. In FactCC mode it reads the probability of the
  wrong class, swaps source and claim, scores the whole text instead of each
  sentence, and crashes on predictions longer than 509 tokens.
- QAGS (Wang et al., 2020) asks an untrained `t5-small` for questions, which
  returns sentiment labels and copied fragments, generates them from the
  reference instead of the prediction, and matches answers by a binary set
  overlap that scores a contradiction as 1.0.
- Coherence cites the entity grid of Barzilay and Lapata (2008) but uses a
  presence-only heuristic without grammatical roles or a trained ranker, and
  it still reads lowercased text, which breaks its language detection.

They stay available for hand-started batch evaluation runs (never in a
grading on submit, `metric_filters.BATCH_ONLY_METRICS`) and will be repaired
in a separate change. Until then their scores should not be reported as the
cited methods.

## Historical results

Migration 184 moved every stored BERTScore and Semantic Similarity result to a
legacy id, `bertscore_lowercased_legacy` and
`semantic_similarity_lowercased_legacy`, shown as "BERTScore on lowercased
text (legacy)" and "Semantic Similarity on lowercased text (legacy)". It
relabels task results, run metrics, run metadata and config snapshots,
judge-run snapshots, report snapshots and run metric rows; numbers, inputs
and the config id a result belongs to stay. On the development database copy
it moved 35,438 BERTScore and 35,914 Semantic Similarity results of nine
projects; none came from the ONNX backend.

An export made before core 2.119 still carries lowercased results under the
fixed ids. Every import path (nested, full and merge) therefore moves them
the same way before it commits (`lowercased_legacy_import.py`). Exports carry
no core version, so the details decide: a cased BERTScore result records
`backend: "bert_score"` and the scorer hash, a cased Semantic Similarity
result its `max_seq_length` and `truncated` flag, and a result without them
is a lowercased one. The run records of the moved rows follow, the imported
project's configs of those rows move to `<old id>-cased`, and the import
result reports the moved rows per metric as `relabelled_lowercased_results`.

Deploy step after the rollout: migration 184 runs as a Helm pre-upgrade hook,
while worker pods of the previous release may still finish batch runs and
store new lowercased results under the fixed ids. Run it once right after the
rollout, when every worker runs core 2.119 or later and before new batch runs
start:

```bash
python /app/scripts/relabel_lowercased_semantic_results.py --dry-run
python /app/scripts/relabel_lowercased_semantic_results.py
```

It applies the same details-based pass as the imports to every project with
evaluation runs, commits per project and prints the moved task results per
project and in total. It is idempotent, so a second run moves nothing. A
config that already holds cased results (because it was run again on the new
workers first) keeps its id, so those results stay with it; its lowercased
rows still get the legacy ids. The imports follow the same rule.

Saved selections keep the fixed metric. As in migration 183, a kept config
gets a new id, `<old id>-cased`: a result belongs to a config through its id,
so under the old id the legacy rows would count as the fixed metric's
results, a run evaluating only missing cells would skip them and the results
grid would show the legacy value as the config's score. The legacy rows stay
readable on the run pages, in the run results and in reports. The legacy ids
only label results: no config may select one, and the worker computes none.

Cross-project leaderboards never rank the legacy ids
(`metric_filters.CROSS_PROJECT_EXCLUDED_METRICS`); the migration deletes the
precomputed BERTScore and Semantic Similarity rows, which return from cased
results at the next recompute. The migration logs every count per project
(per organization for organization settings) and in total.
