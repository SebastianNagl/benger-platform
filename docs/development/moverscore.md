# MoverScore

`moverscore` implements the complete algorithm in Zhao et al. (2019), using
[`moverscore.py` at upstream commit 0459a3b3](https://github.com/AIPHES/emnlp19-moverscore/blob/0459a3b3b3bd73baa0cc515a355228ee5a2887e0/moverscore.py)
as its numerical reference. The simplified `moverscore_v2.py` is a different
variant with final-layer DistilBERT and a different score formula.

## Model and score

BenGER defaults to `bert-base-multilingual-uncased`, revision
`7cbf9a625e29989f6b9c6c2fa68234c304f7e38f`, because the evaluations contain
German legal text. The uncased checkpoint was trained on lowercased,
accent-stripped text, which is exactly the input the reference tokenization
produces (see below). The authors' default checkpoint is English MNLI-finetuned
BERT. Their [README](https://github.com/AIPHES/emnlp19-moverscore/blob/0459a3b3b3bd73baa0cc515a355228ee5a2887e0/README.md)
calls for multilingual BERT for other languages. Changing the model changes
the condition being measured and must be reported with the results.

Each sentence is tokenized with BERT WordPiece and truncated to 510 content
tokens. The complete reference explicitly enables lowercasing, and BERT's
basic tokenizer then also strips accents: `Käufer` becomes `kaufer` and
`gemäß` becomes `gemaß` (`ß` is kept). BenGER retains both steps for every
model, so a cased checkpoint would receive input it was not trained on. Each of the final
five transformer layers is normalized per token. Their elementwise minimum,
mean and maximum are concatenated. After filtering, each overlapping n-gram
is pooled with IDF weights, normalized, and compared using squared Euclidean
distance. POT solves transport with the reference implementation's epsilon
normalization and maximum-ground-distance penalty for unequal mass.
The score is `1 - EMD`, which can be negative. The UI and report snapshots
treat it as a raw score, so it is neither clamped nor converted
to a percentage, and report histograms bin the observed range. It has no pass
threshold: its rows store `passed` as empty and count toward neither passed
nor failed samples or the pass rate.

Saved `metric_parameters` accept:

| Parameter | Default | Meaning |
| --- | --- | --- |
| `model_name` | `bert-base-multilingual-uncased` | BERT model id, local BERT directory, or `authors-mnli-bert` |
| `revision` | Pinned multilingual revision above | Hugging Face model revision |
| `n_gram` | `1` | Positive integer; overlapping windows, shortened when the sentence has fewer retained tokens |
| `remove_subwords` | `true` | Remove WordPiece continuation tokens containing `##` |
| `stop_words` | `[]` | Exact token strings to exclude; ASCII punctuation is always excluded |

For `authors-mnli-bert`, extract the authors'
[MNLI_BERT.zip release asset](https://github.com/AIPHES/emnlp19-moverscore/releases/tag/0.6)
and set `BENGER_MOVERSCORE_MNLI_PATH` to its directory. The checkpoint SHA-256
is `4d4c649edd9ada5d88e898eae818a4a25374b639957834ca61809e08de7c0b6c`.
The metric details record model, revision or local checkpoint hash, layer
aggregation, transport cost, controls, reference commit and IDF corpus identity.
Native PyTorch on x86 is supported. ARM and explicit ONNX requests fail with
an explanatory error; they never select a pooled substitute.

## Corpus IDF and evaluation runs

IDF is `log((N + 1) / (document_frequency + 1))`. A token is counted at most
once per document, including the reference's special tokens and truncation.
Reference and hypothesis dictionaries are fitted separately. As in the
original batch call, the corpus is pooled per project field: for each
evaluation config and reference field, the reference side holds every task
reference of the project once and the hypothesis side holds every answer of
every model and annotator in the project, whatever the run's own filters. All
systems are therefore scored with the same weights, and an annotator who
answered a single task still gets the field's IDF. Each corpus has an
`idf_version`, a hash of the model identity and the corpus, which every score
records in `details.idf_version`. When a run's corpus differs from the one a
stored MoverScore of that config rests on, for example because a missing-only
run adds a model, the run re-scores that config for every model and answer of
the project field that has no score under the new version. The current
MoverScores of a project field therefore always share one IDF. Older rows of
earlier runs keep their version as history. Because the IDF belongs to one
project field, MoverScores of different projects are not comparable: the
cross-project LLM leaderboards (every scope, and the per-model view across
projects) never rank MoverScore, and migration 182 deletes any precomputed
MoverScore leaderboard row. Compare systems on MoverScore within a project,
in its results and reports. A MoverScore that fails is stored as an error row
with its cause.
Weights, document counts and the version are stored under
`eval_metadata.moverscore_corpora`; resumes reuse them, and API responses and
relabel snapshots omit them. Each cell receives those frozen weights, rather
than fitting IDF to itself. Other metrics do not load this context. If a
config's model cannot load (for example on ARM), only that config's cells fail,
with the cause; the run's other metrics still run.

The run's orchestrator builds the corpus before it dispatches any cell, so its
memory and time grow with the project, not with the run's own filters. It
reads only the answer columns (`response_content`, `parsed_annotation`, an
annotation's `result`), 500 subjects per query, never a generation's prompt,
reasoning or request record, and hashes `idf_version` piece by piece instead
of building one string of every answer. Tokenization stops once a text's
first 510 tokens are known: BERT splits on whitespace before every other step,
so a prefix cut at a space tokenizes to exactly the reference's leading
tokens, and long answers cost no more than short ones. One cell scores one
pair truncated to 510 tokens, so its memory does not depend on answer length
(about 1 GiB per worker process with the default model). Before these bounds,
the orchestrator of the Qwen4 ZJS Fälle MoverScore run loaded every whole
generation of the project at once, was OOM-killed at the 6 Gi pod limit, and
left its run `running`; such runs are now failed by the beat reaper
(`shared/orphaned_evaluation_runs.py`).

A single document per side gives every observed token zero IDF. BenGER reports
this as an error instead of returning the reference code's misleading perfect
score. A text whose tokens are all punctuation, stop words or subwords fails
with its own message. MoverScore is therefore batch only: the grading on submit has no corpus,
so the method selector marks it as batch only and on-submit dispatch leaves it
out. The Python scorer fits IDF to its complete paired lists, or receives a
frozen `idf_context`, whose model must match the scoring model.

## Historical identity

The previous algorithm's results keep the label `word_mover_legacy`, displayed
as `Word-level mover distance (legacy)`. It embedded whitespace words
separately and used uniform mass and cosine distance. Its stored scores stay
readable under that label, but it is never computed again: its implementation
is removed, the API refuses a config or run that names it (422), and the
worker fails such a config with an error. Migration 183 moved every saved
selection of it (project evaluation configs and their cached metric lists,
organization settings, wizard drafts) to `moverscore`, and project import
applies the same move (`metric_filters.move_legacy_selection`). A moved config
gets the id `<old id>-zhao2019`, so the legacy rows under the old id are not
taken for paper MoverScore results, and keeps every other setting. A legacy
config whose prediction and reference fields a `moverscore` config already
covers is dropped, so a project offers one MoverScore. Migration 182 changes historical metric keys, aggregate keys,
config selections, snapshots, stored report content and display names to
that identity; the next leaderboard recompute rebuilds the legacy rows. Config ids,
score values and input texts remain intact, and no score is recomputed.
The narrow metric-key mirror limits the result backfill to MoverScore rows,
and its existing metrics trigger keeps it current. New MoverScore
configs select the contextual algorithm. Drain old evaluation workers before
applying the migration and starting the new workers, so an old worker cannot
write its legacy score under the reused `moverscore` id. Old publication exports that still
contain `moverscore` predate this migration and represent the legacy algorithm;
they must not be interpreted as the new metric.

## Independent reference verification

The regression manifest and frozen contextual states are in
`services/workers/tests/moverscore_reference/`. English pairs use the authors'
MNLI checkpoint, and German pairs, including umlauts, use the uncased
multilingual checkpoint. The original
code runs with `pytorch-pretrained-bert==0.6.2` and `pyemd==1.1.0` in a separate
test environment. The multilingual checkpoint also runs through that old BERT
engine, independently of the new Transformers encoder. CPU placement and the
removed NumPy `float` alias are adapted at runtime; scoring source is unchanged.
Across both languages and four n-gram/subword/stopword settings, the largest
observed absolute score difference was `2.78e-7`, below the `2e-6` tolerance.

Offline CI replays frozen tokenization and contextual states at the external
model boundary, then executes IDF, layer aggregation, filtering, n-grams,
normalization and POT against the stored upstream scores. The development
oracle also checks both live encoders. No model download or optional skip is
needed for these regression tests.

To regenerate, provision a Python 3.13 test environment with CPU PyTorch 2.14.1,
Transformers 4.57.6, NumPy 2.5.5, POT 0.9.7.post1, original `moverscore==1.0.3`,
`pytorch-pretrained-bert==0.6.2` and `pyemd==1.1.0`. Download the pinned upstream
source and authors' checkpoint outside the checkout:

```sh
gh-axi api 'repos/AIPHES/emnlp19-moverscore/contents/moverscore.py?ref=0459a3b3b3bd73baa0cc515a355228ee5a2887e0' --jq .content --full | base64 -d > /tmp/original_moverscore.py
gh-axi release download 0.6 -R AIPHES/emnlp19-moverscore --pattern MNLI_BERT.zip --dir /tmp/moverscore-assets
unzip /tmp/moverscore-assets/MNLI_BERT.zip -d /tmp/moverscore-assets/mnli
```

Run `services/workers/tests/moverscore_reference/generate.py` with
`--reference-source /tmp/original_moverscore.py`,
`--mnli-dir /tmp/moverscore-assets/mnli` and
`--output-dir services/workers/tests/moverscore_reference` from the repository
root. The manifest records the source and checkpoint hashes, inputs, settings,
reference scores and live comparison errors. Fixtures are generator output.

## Benchathon comparison

A read-only local copy of Benchathon supplied all 15 tasks for three systems.
The newest successfully parsed response per task and system was scored against
the complete task reference. Faithful scoring used uncased multilingual BERT, unigrams,
subword removal, no stopwords and one pooled IDF: the 15 task references
and all 45 answers of the three systems.
Legacy scoring used its unchanged multilingual MiniLM and POT implementation.

| System id | Pairs | Legacy mean | Faithful mean | Mean change |
| --- | ---: | ---: | ---: | ---: |
| `wm-gemma-none` | 15 | 0.904326 | 0.348622 | -0.555703 |
| `gpt-5.4-mini` | 15 | 0.892193 | 0.342984 | -0.549209 |
| `wm-gpt-oss-none` | 15 | 0.885716 | 0.316549 | -0.569167 |

The ranking of these three systems is unchanged. Across 45 pairs, scores fell
by 0.558026 on average, with changes from -0.682939 to -0.446331. These are
different metrics, so the scale shift is expected and cannot be treated as a
quality decline. The complete algorithm's 510-token limit also differs from
the legacy algorithm's full whitespace-word input. This small comparison does
not establish ranking stability for other systems or studies.

The source project was `3dd112dc-e20e-4dc7-9ab5-a183f00b7486`. The task and
generation ids and raw input snapshot remain in the task's external evidence
directory under `moverscore-faithful/`, whose per-pair scores predate the
uncased model and the pooled corpus; the input JSONL SHA-256
is `1dd7b1a2df5e8e7d0e3fdd2fdb21853f3ed460308e865093d7b2971a30989010`.
Historical database scores and publication exports were not recomputed.
