# Factuality and coherence metrics

Platform results feed papers, so each of these metrics computes the method of
the paper it names, with its deviations stated here and recorded in every
result. FactCC, SummaC-ZS and QAGS compare an answer (the prediction) with the
reference solution; Coherence reads the answer alone. All four run in batch
evaluation only, never in a grading on submit
(`metric_filters.BATCH_ONLY_METRICS`), on PyTorch only (a worker that prefers
ONNX refuses them rather than compute something else), and read the text
exactly as it is stored. None of the papers defines a pass threshold, so their
rows count toward neither passed nor failed samples, and a failed computation
becomes an error row that names its cause.

Before core 2.120 the three older metrics did not compute what their names
claimed; [Historical results](#historical-results) describes what they did and
how their results are kept. The implementations live in
`services/workers/ml_evaluation/backends/` (`factcc_impl.py`,
`summac_impl.py`, `qags_impl.py`, `entity_graph_impl.py`), the reference tests
in `services/workers/tests/test_factuality_metrics.py`.

The German examples below use one reference and three answers:

> Reference: "Der Käufer K hat gegen den Verkäufer V einen Anspruch auf
> Übergabe und Übereignung der Kaufsache gemäß § 433 Abs. 1 S. 1 BGB. Der
> Kaufvertrag wurde am Montag in München wirksam geschlossen. Der Kaufpreis
> beträgt 500 Euro."
>
> Consistent: "K kann von V nach § 433 I 1 BGB verlangen, dass V ihm die
> Sache übergibt und das Eigentum verschafft. Der Vertrag wurde am Montag in
> München geschlossen. K muss 500 Euro zahlen."
>
> Contradiction: "K hat gegen V keinen Anspruch, da der Kaufvertrag nach § 142
> Abs. 1 BGB nichtig ist. Der Vertrag wurde am Freitag in Hamburg geschlossen.
> Der Kaufpreis beträgt 900 Euro."

| Metric | Consistent | Contradiction | Reference itself | Range |
| --- | ---: | ---: | ---: | --- |
| SummaC-ZS | 0.91 | -0.98 | 0.85 | -1 to 1 |
| QAGS | 0.85 | 0.10 | 1.00 | 0 to 1 |

## Language

The platform's answers are German, while FactCC exists only as an English
model. `ml_evaluation/text_units.py` decides the language of a text by its
function words (der, und, ist, nicht and so on against the, and, is, of), and
leaves it undecided when a text has fewer than three. No metric refuses a
language: users decide what they score. Each result records the detected
language, and carries a warning when the models were not made for it (FactCC
on text that is not English, QAGS and Coherence on English text).

Sentences are split at line breaks first, since the headings of a Gutachten
("A. Anspruch aus § 433 BGB") stand on their own line, and then by NLTK's
Punkt model of the language. The German model gets the abbreviations of legal
writing it lacks (Abs., S., gem., i.V.m., i.S.d., vgl., Rn. and others), so
"gem. § 280 Abs. 1 S. 1 BGB" no longer ends three sentences early.

## FactCC

`factcc` is FactCC of Kryściński, McCann, Xiong and Socher (2020),
"Evaluating the Factual Consistency of Abstractive Text Summarization"
(EMNLP). FactCC is a trained classifier: English `bert-base-uncased`
fine-tuned on claim sentences of CNN/DailyMail articles and synthetic
corruptions of them. The metric runs the authors' checkpoint as ported to
Hugging Face (`manueldeprada/FactCC`, revision `c7b3148`), exactly as the
port's model card calls it: the reference is segment A and one sentence of
the answer segment B, only the reference is cut to fit the 512-token input,
and the score of a sentence is the probability of the label CORRECT. Since
the model was trained and evaluated on single claim sentences, the score of
an answer is the mean over its sentences. The test reproduces the model
card's example (its wrong summary scores 0.002 and is labelled INCORRECT).

Every result records the checkpoint and revision, the probability per
sentence (the first 50), the reference's token count and `source_truncated`
when the reference was longer than the input left for it. A long answer is
never cut, because each sentence is scored on its own.

Limits:

- FactCC is trained on English news. On German text its scores are
  unreliable, so a German result carries a warning that points to SummaC-ZS.
  A German FactCC would need the model retrained on German data with the
  paper's recipe, which no published checkpoint provides.
- The reference is read up to the 512-token input minus the sentence, about
  350 English words. Claims about the later part of a long reference are
  judged without it.

## SummaC-ZS

`summac_zs` is the zero-shot SummaC model of Laban, Schnabel, Bennett and
Hearst (2022), "SummaC: Re-Visiting NLI-based Models for Inconsistency
Detection in Summarization" (TACL), ported from the authors'
`summac/model_summac.py` with the settings of their README (sentence
granularity, maximum over reference sentences, mean over answer sentences,
entailment minus contradiction). Both texts are split into sentences, and
sentences of ten characters or fewer are dropped, as upstream. A natural
language inference model scores every pair of a reference sentence and an
answer sentence; for each answer sentence the strongest entailment minus the
strongest contradiction gives a value in -1 to 1, and the score is their
mean. Run with the paper's model (`model_name: "vitc"`), the port reproduces
the two scores printed in the upstream README (0.582 and 0.877).

The paper's model is English, so the default is the multilingual
`MoritzLaurer/mDeBERTa-v3-base-xnli-multilingual-nli-2mil7` (revision
`b5113eb`): mDeBERTa-v3-base fine-tuned on XNLI and on MNLI, ANLI, Fever-NLI,
LingNLI and WANLI machine-translated into 26 languages, German among them.
Fever-NLI makes it, like the paper's VitaminC model, a model trained on
fact verification.

Every result records the model and revision, the sentence counts, the
splitter language of each text, the number of sentence pairs longer than
500 tokens, and per answer sentence (the first 50) its entailment,
contradiction and score.

Limits:

- The reference keeps its first 100 sentences (upstream `max_doc_sents`);
  `reference_truncated` says when it had more.
- Each sentence pair is cut to 500 tokens, which only a single very long
  sentence reaches (`truncated_pairs`).
- Upstream returns 0 when either text has no sentence longer than ten
  characters; here that is an error and no score is stored.

## QAGS

`qags` is QAGS of Wang, Cho and Lewis (2020), "Asking and Answering
Questions to Evaluate the Factual Consistency of Summaries" (ACL), with the
steps and settings of the paper (section 4, appendix B) and the authors'
`qg_utils.py` and `qa_utils.py`. The answer plays the part of the summary
and the reference the part of the source article:

1. The named entities and noun chunks of the answer are the answer
   candidates; ten are used, sampled when there are more and repeated when
   there are fewer.
2. A question generation model writes ten questions per candidate by beam
   search (ten beams, length penalty 1.0, no repeated trigrams, 8 to 60
   tokens).
3. Questions the QA model cannot answer from the answer are dropped, the
   rest are sorted by probability, cut after the first question mark, and
   dropped when they lack one, repeat an earlier one or have fewer than three
   tokens. The 20 most probable are asked; when fewer remain, random
   generated questions fill up to 20, as upstream.
4. A QA model that can answer "no answer" answers each question from the
   answer and from the reference.
5. The two answers are compared by SQuAD token F1 (1 when both are "no
   answer", 0 when only one is), and QAGS is the mean over the 20 questions.

The paper's models are English, so German ones replace them:

| Step | Paper | Here |
| --- | --- | --- |
| Answer candidates | spaCy `en_core_web_lg` | spaCy `de_core_news_md` |
| Question generation | BART-large fine-tuned on NewsQA | `lmqg/mt5-base-dequad-qg` (revision `d60d8fd`), mT5-base fine-tuned for answer-aware question generation on GermanQuAD (Ushio, Alva-Manchego and Camacho-Collados, 2022, EMNLP) |
| Question answering | BERT-large on SQuAD 2.0 | `deutsche-telekom/electra-base-de-squad2` (revision `ed28bfc`), German ELECTRA on deQuAD 2.0, the German SQuAD 2.0 with unanswerable questions |
| Answer normalisation | SQuAD (English articles) | MLQA's German rule (Lewis et al., 2020, ACL): German articles, Unicode punctuation |

The question model marks the answer with `<hl>` inside the text, where the
paper's BART model received it after a marker token. Sampling uses the fixed
seed 0, so a score is reproducible. Every result records the three models and
revisions, the answer candidates, every question with both answers and their
F1, how many questions passed the filters and how many were filled at
random.

Limits:

- The question model reads 512 tokens. For a longer answer it reads the
  sentences around each answer candidate that fit, and `qg_windowed` counts
  the candidates read that way. The QA model reads long texts in overlapping
  windows of 384 tokens (stride 128), as SQuAD models do, so neither text is
  cut.
- Ten answer candidates cover only part of a long Gutachten, as in the paper,
  where summaries were short.
- It is slow: about 40 seconds for the short pair above and four to seven
  minutes for a real answer against its reference solution
  ([Run time and memory](#run-time-and-memory)); question generation and
  reading the long reference take most of it.

## Coherence

`coherence` is the entity graph of Guinaudeau and Strube (2013),
"Graph-based Local Coherence Modeling" (ACL), the unsupervised form of the
entity grid of Barzilay and Lapata (2008). The grid's ranking SVM is trained
on texts and their sentence permutations, of which there are none for German
legal writing; the entity graph needs no training. With the paper's best
setting for telling a text from its permutations (projection P_Acc with
distance, no coreference resolution):

1. Every noun is a discourse entity, identified by its lemma.
2. Its weight in a sentence is its grammatical role there: 3 as subject, 2
   as object, 1 otherwise; a noun named several times in a sentence takes its
   highest role.
3. Each sentence links to every later sentence that shares an entity, with
   the weight sum of w(e, i) times w(e, k) over the shared entities, divided
   by the distance k - i.
4. Coherence is the average outdegree: the sum of all link weights divided by
   the number of sentences.

The roles come from the dependency parser of spaCy's `de_core_news_md`
(TIGER labels): `sb` is the subject, `oa`, `oa2`, `da` and `og` (accusative,
dative and genitive objects) are objects, and every other label, the agent of
a passive ("von V") among them, is other. A noun in a coordination ("K und V
schließen einen Vertrag") takes the role of the coordination. The test checks
the computation against Table 2 of the paper (average outdegree 3.25) and the
roles on German sentences.

The score is 0 when no two sentences share a noun and has no upper bound: it
grows with how densely sentences share entities in prominent roles. Compare
it between answers to the same task, never as a percentage. Coherence reads
only the answer, so a config of it is graded once per prediction field
whatever reference fields it lists (`reference_free`). Every result records
the spaCy model, sentence and entity counts, the number of links and the
shared entities with their roles. The text is read whole.

Limits:

- On a German news paragraph the original order scores above 98.5% of random
  sentence permutations, in line with the paper's 0.889 on English news. On a
  short Gutachten it scores above only 22% of them, and 36% without the
  heading and the conclusion: the parties K and V appear in nearly every
  sentence and the conclusion repeats the opening, so the score says little
  about the structure of legal answers.
- Without coreference resolution a pronoun ("er", "dieser") is no mention of
  its noun.

## Run time and memory

Measured on two answers of the development data (2,700 and 3,700
characters) against their reference solutions (19,900 and 36,500
characters), each metric in a fresh process with three CPU threads, one
fork's share of a worker pod:

| Metric | Time per answer | Peak private memory |
| --- | --- | --- |
| FactCC | 18-21 s | 0.4 GB, plus the shared model file |
| SummaC-ZS | 3-5 min (2,100 sentence pairs for the first) | 2.4 GB |
| QAGS | 4-7 min | 2.5 GB, plus 1.9 GB of shared model files |
| Coherence | 3 s | 0.6 GB |

A run of 15 answers with SummaC-ZS and QAGS therefore takes two to three hours
on one worker pod. Such runs are started by hand, which is why the metrics
are batch-only.

A worker pod has 6 GiB and two forks, and each cell computes every metric of
its run, so two rules keep the neural metrics within it
(`backends/hf_models.py`). Only one fork of a pod computes FactCC, SummaC-ZS
or QAGS at a time, the other waits; PyTorch already spreads one computation
over every core, so this costs little throughput. Afterwards the fork drops
the models, so it never holds the models of several metrics next to the
embedding models of BERTScore or MoverScore; reloading takes seconds.
Without these rules the first end-to-end run of these metrics lost both
forks to the OOM killer, once one fork held the SummaC-ZS and QAGS models
together.

SummaC-ZS scores its sentence pairs in batches of similar length, which
saves padding and a third of the time; every pair gets the same
probabilities as in upstream's order, and the test checks this against
scoring each pair alone. QAGS asks the QA model each distinct question once
per text, and generates the questions of each distinct answer candidate once:
a short answer has fewer than ten candidates, so they repeat, and beam search
gives a repeated input the same ten questions again. On the 15 one-sentence
answers of the QA full-workflow E2E spec (1 to 11 distinct candidates) this
cut QAGS from 861 to 392 seconds on two CPU cores, with the same questions,
answers and score for every answer; a long answer, with ten or more distinct
candidates, gains nothing.

## Historical results

Before core 2.120 the three metrics did not compute what their names claim:

- FactCC ran an entailment-only SummaC variant with an English NLI model by
  default and recorded no trace of it. With `method: "factcc"` it read the
  probability of the wrong class, swapped source and claim, scored the whole
  answer at once and crashed on answers longer than 509 tokens.
- QAGS asked an untrained `t5-small` for questions, which returned sentiment
  labels and copied fragments, asked them about the reference instead of the
  answer, and counted an answer as matching at a set overlap of 0.5, which
  scored a contradiction as 1.0.
- Coherence cited the entity grid but combined a presence count without
  roles with the cosine of adjacent sentence embeddings, on lowercased text,
  which broke its language detection.

Migration 185 moved every stored result of them to a legacy id,
`factcc_legacy`, `qags_legacy` and `coherence_legacy`, shown as "FactCC,
earlier implementation (legacy)", "QAGS, earlier implementation (legacy)" and
"Coherence, earlier heuristic (legacy)". Like migration 184 for BERTScore and
Semantic Similarity ([semantic metrics](semantic-metrics.md)), it relabels
task results, run metrics, run metadata and config snapshots, judge-run
snapshots, report snapshots and run metric rows; numbers, inputs and the
config id a result belongs to stay. Saved selections keep the fixed metric
under a new config id (`<old id>-kryscinski2020`, `-wang2020`,
`-entitygraph`), so the legacy rows never count as the new metric's results
and a run evaluating only missing cells computes them again. A FactCC config
also loses its `method` parameter. The migration deletes the precomputed
leaderboard rows of the three metrics and logs every count per project. On
the development database copy it moved 2,068 Coherence results of five
projects and their 80 runs, three saved Coherence configs and three report
snapshots, and deleted 12 leaderboard rows; there were no FactCC or QAGS
results. Numbers and inputs of the moved results were unchanged.

Imports and the post-rollout command treat both migrations alike
(`legacy_result_import.py`): a result of the current implementation records
its checkpoint `revision` (FactCC), its `qg_model` (QAGS) or its entity
graph's `edge_count` (Coherence), and a result without it gets the legacy id.
After the rollout, when every worker runs core 2.120, run once:

```bash
python /app/scripts/relabel_legacy_results.py --dry-run
python /app/scripts/relabel_legacy_results.py
```
