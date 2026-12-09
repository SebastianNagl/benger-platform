# Evaluation Metrics Reference

Complete reference for all 44 evaluation metrics implemented in BenGER.

## Quick Reference

| Category | Metrics | Use Case |
|----------|---------|----------|
| Classification | exact_match, accuracy, precision, recall, f1, cohen_kappa, confusion_matrix | Binary/multi-class answers |
| Multi-label | jaccard, hamming_loss, subset_accuracy, token_f1 | Multiple selections, checkbox answers |
| Numeric | mae, rmse, mape, r2, correlation | Rating scales, numeric answers |
| Ranking | weighted_kappa, spearman_correlation, kendall_tau, ndcg, map | Ordered lists, rankings |
| Lexical | bleu, rouge, meteor, chrf, edit_distance | Text generation, summarization |
| Semantic | bertscore, moverscore, semantic_similarity | Paraphrase detection, meaning comparison |
| Factuality | factcc, summac_zs, qags | Fact checking, consistency |
| Discourse | coherence | Structure of the answer itself |
| Structured | json_accuracy, schema_validation, field_accuracy | JSON/structured outputs |
| Span | span_exact_match, iou, partial_match, boundary_accuracy | NER, span extraction |
| Hierarchical | hierarchical_f1, path_accuracy, lca_accuracy | Taxonomy classification |

---

## Classification Metrics

### exact_match
**Description:** Checks if prediction exactly matches ground truth (case-insensitive, whitespace-normalized).
**Citation:** Standard metric
**Output:** 1.0 (match) or 0.0 (no match)
**When to use:** Binary yes/no questions, single correct answer

### accuracy
**Description:** Proportion of correct predictions out of total predictions.
**Citation:** Standard metric
**Output:** 0.0 - 1.0
**When to use:** Multi-class classification with balanced classes

### precision
**Description:** Proportion of true positives among predicted positives.
**Citation:** Standard metric
**Formula:** TP / (TP + FP)
**Output:** 0.0 - 1.0
**When to use:** When false positives are costly

### recall
**Description:** Proportion of true positives among actual positives.
**Citation:** Standard metric
**Formula:** TP / (TP + FN)
**Output:** 0.0 - 1.0
**When to use:** When false negatives are costly

### f1
**Description:** Harmonic mean of precision and recall.
**Citation:** Standard metric
**Formula:** 2 * (precision * recall) / (precision + recall)
**Output:** 0.0 - 1.0
**When to use:** Balance between precision and recall

### cohen_kappa
**Description:** Inter-rater agreement accounting for chance.
**Citation:** Cohen, J. (1960). A coefficient of agreement for nominal scales. Educational and Psychological Measurement.
**Output:** -1.0 to 1.0 (1.0 = perfect agreement, 0 = chance, negative = worse than chance)
**When to use:** Comparing two annotators

### confusion_matrix
**Description:** Table showing true vs predicted class counts.
**Citation:** Standard metric
**Output:** NxN matrix for N classes
**When to use:** Detailed error analysis

---

## Multi-Label Metrics

### jaccard
**Description:** Intersection over union of predicted and actual label sets.
**Citation:** Jaccard, P. (1912). The distribution of the flora in the alpine zone.
**Formula:** |A ∩ B| / |A ∪ B|
**Output:** 0.0 - 1.0
**When to use:** Multiple correct labels, partial credit needed

### hamming_loss
**Description:** Fraction of labels incorrectly predicted.
**Citation:** Standard metric
**Output:** 0.0 - 1.0 (lower is better)
**When to use:** All labels equally important

### subset_accuracy
**Description:** Requires exact match of entire label set.
**Citation:** Standard metric
**Output:** 1.0 (exact match) or 0.0
**When to use:** All-or-nothing evaluation

### token_f1
**Description:** F1 score computed on token level.
**Citation:** Standard metric
**Output:** 0.0 - 1.0
**When to use:** Partial credit for overlapping tokens

---

## Numeric Metrics

### mae
**Description:** Mean Absolute Error - average absolute difference.
**Citation:** Standard metric
**Formula:** Σ|predicted - actual| / n
**Output:** 0+ (lower is better)
**When to use:** Numeric predictions, interpretable error

### rmse
**Description:** Root Mean Square Error - penalizes large errors more.
**Citation:** Standard metric
**Formula:** √(Σ(predicted - actual)² / n)
**Output:** 0+ (lower is better)
**When to use:** Large errors are especially bad

### mape
**Description:** Mean Absolute Percentage Error.
**Citation:** Standard metric
**Formula:** Σ|predicted - actual| / actual * 100
**Output:** 0%+ (lower is better)
**When to use:** Relative error interpretation

### r2
**Description:** Coefficient of determination - explained variance.
**Citation:** Standard metric
**Formula:** 1 - SS_res / SS_tot
**Output:** -∞ to 1.0 (1.0 = perfect)
**When to use:** Regression quality assessment

### correlation
**Description:** Pearson correlation coefficient.
**Citation:** Standard metric
**Output:** -1.0 to 1.0
**When to use:** Linear relationship strength

---

## Ranking Metrics

### weighted_kappa
**Description:** Cohen's kappa with ordinal weights.
**Citation:** Cohen, J. (1968). Weighted kappa.
**Output:** -1.0 to 1.0
**Parameters:** `weights`: "linear" or "quadratic"
**When to use:** Ordinal scales (e.g., 1-5 ratings)

### spearman_correlation
**Description:** Rank correlation (monotonic relationships).
**Citation:** Spearman, C. (1904). The proof and measurement of association.
**Output:** -1.0 to 1.0
**When to use:** Ranking agreement, ordinal data

### kendall_tau
**Description:** Rank correlation based on concordant/discordant pairs.
**Citation:** Kendall, M. (1938). A new measure of rank correlation.
**Output:** -1.0 to 1.0
**When to use:** Small samples, robust to outliers

### ndcg
**Description:** Normalized Discounted Cumulative Gain.
**Citation:** Järvelin & Kekäläinen (2002). Cumulated gain-based evaluation of IR techniques.
**Output:** 0.0 - 1.0
**Parameters:** `k`: top-k cutoff
**When to use:** Information retrieval, recommendation

### map
**Description:** Mean Average Precision.
**Citation:** Standard IR metric
**Output:** 0.0 - 1.0
**When to use:** Ranked retrieval results

---

## Lexical Metrics

### bleu
**Description:** Bilingual Evaluation Understudy - n-gram precision with brevity penalty.
**Citation:** Papineni et al. (2002). BLEU: a Method for Automatic Evaluation of Machine Translation. ACL.
**Output:** 0.0 - 1.0
**Parameters:** `max_order`: 1-4 (default: 4), `weights`: n-gram weights
**When to use:** Machine translation, text generation

### rouge
**Description:** Recall-Oriented Understudy for Gisting Evaluation.
**Citation:** Lin, C. (2004). ROUGE: A Package for Automatic Evaluation of Summaries. ACL Workshop.
**Output:** 0.0 - 1.0 (precision, recall, F1)
**Parameters:** `variant`: "rouge1", "rouge2", "rougeL"
**When to use:** Summarization, text generation

### meteor
**Description:** Metric for Evaluation of Translation with Explicit ORdering.
**Citation:** Banerjee & Lavie (2005). METEOR: An Automatic Metric for MT Evaluation. ACL Workshop.
**Output:** 0.0 - 1.0
**When to use:** Machine translation (considers synonyms, stems)

### chrf
**Description:** Character n-gram F-score.
**Citation:** Popović, M. (2015). chrF: character n-gram F-score for automatic MT evaluation. WMT.
**Output:** 0.0 - 100.0
**Parameters:** `n_char`: character n-gram size, `n_word`: word n-gram size
**When to use:** Morphologically rich languages, robust to tokenization

### edit_distance
**Description:** Levenshtein distance normalized by length.
**Citation:** Levenshtein, V. (1966). Binary codes capable of correcting deletions.
**Output:** 0.0 - 1.0 (1.0 = identical)
**When to use:** Typo detection, string similarity

---

## Semantic Metrics

These metrics run in batch evaluation only. A grading on submit (immediate
evaluation) never runs them, and the evaluation setup marks them "batch only"
while immediate evaluation is on (`metric_filters.BATCH_ONLY_METRICS`).

### bertscore
**Description:** Token-level contextual embedding similarity, computed by the `bert_score` package on the stored (cased) text: multilingual cased BERT, layer 9, no IDF, F1 rescaled with the German baseline.
**Citation:** Zhang et al. (2020). BERTScore: Evaluating Text Generation with BERT. ICLR.
**Output:** rescaled F1, usually between 0 and 1 but negative for unrelated text; precision, recall, F1 and the `bert_score` hash in the details. No pass threshold.
**Parameters:** see [semantic metric parameters by backend](../../evaluation-metric-parameters.md#semantic-metric-parameters-by-backend)
**Limits:** reads the first 512 tokens (`details.truncated`); PyTorch only, an ONNX worker refuses. See [semantic metrics](../../development/semantic-metrics.md).
**When to use:** Semantic similarity, paraphrase detection
Results computed before core 2.119 read lowercased text and carry `bertscore_lowercased_legacy`.

### moverscore

Complete Zhao et al. (2019) MoverScore, using contextual multilingual BERT,
last-five-layer aggregation, corpus IDF and squared-distance transport. The
score is `1 - EMD` and can be negative. It runs in batch evaluations only,
because IDF is fitted over the project's pooled answers. Model, n-gram and corpus settings are
specified in the [MoverScore contract](../../development/moverscore.md).
Historical whitespace-word scores use `word_mover_legacy`, displayed as
"Word-level mover distance (legacy)". That label only marks old results: no
config can select it and nothing computes it (migration 183 moved the saved
configs to `moverscore`).

### semantic_similarity
**Description:** Cosine similarity of sentence embeddings of the stored (cased) text, `paraphrase-multilingual-MiniLM-L12-v2` by default (parameter `model`).
**Citation:** Reimers & Gurevych (2019). Sentence-BERT. EMNLP.
**Output:** -1.0 - 1.0
**Limits:** the default model reads the first 128 tokens (`details.truncated`). See [semantic metrics](../../development/semantic-metrics.md).
**When to use:** Quick semantic similarity check of short answers
Results computed before core 2.119 read lowercased text and carry `semantic_similarity_lowercased_legacy`.
Like `word_mover_legacy`, the two lowercased legacy labels only mark old results: no config can select them and nothing computes them.

---

## Factuality Metrics

Like the semantic metrics, these run in batch evaluation only, never in a
grading on submit. Methods, models and limits:
[factuality and coherence metrics](../../development/factuality-metrics.md).

### factcc
**Description:** The authors' FactCC classifier (English BERT) on each sentence of the prediction against the reference; mean P(CORRECT).
**Citation:** Kryściński et al. (2020). Evaluating the Factual Consistency of Abstractive Text Summarization. EMNLP.
**Output:** 0.0 - 1.0
**Limits:** trained on English only; German results carry a warning and are unreliable.
**When to use:** English answers checked against an English reference

### summac_zs
**Description:** SummaC-ZS: per prediction sentence the strongest entailment minus the strongest contradiction by a reference sentence, averaged, with a multilingual NLI model.
**Citation:** Laban et al. (2022). SummaC: Re-Visiting NLI-based Models for Inconsistency Detection in Summarization. TACL.
**Output:** -1.0 - 1.0
**Parameters:** `model_name`: "mdeberta-xnli" (default) or "vitc" (the paper's English model)
**When to use:** Factual consistency of German answers

### qags
**Description:** Questions generated about the prediction are answered from the prediction and from the reference; mean answer F1. German question generation and answering models.
**Citation:** Wang et al. (2020). Asking and Answering Questions to Evaluate the Factual Consistency of Summaries. ACL.
**Output:** 0.0 - 1.0
**When to use:** Interpretable factual consistency (every question and both answers are stored)

Results computed before core 2.120 carry `factcc_legacy` and `qags_legacy`: no config can select them and nothing computes them.

## Discourse Metrics

### coherence
**Description:** Entity graph: average outdegree of the projection of sentences sharing nouns, weighted by grammatical role (spaCy German parser) and divided by sentence distance. Reads the prediction only.
**Citation:** Guinaudeau & Strube (2013). Graph-based Local Coherence Modeling. ACL.
**Output:** 0 and up (no upper bound)
**When to use:** Comparing the structure of answers to the same task

Results computed before core 2.120 carry `coherence_legacy`.

---

## Structured Data Metrics

### json_accuracy
**Description:** Exact match of JSON structure and values.
**Citation:** Standard metric
**Output:** 1.0 (match) or 0.0
**When to use:** Structured output validation

### schema_validation
**Description:** JSON Schema compliance checking.
**Citation:** Standard metric
**Output:** 1.0 (valid) or 0.0 (invalid)
**When to use:** Output format validation

### field_accuracy
**Description:** Per-field accuracy for structured data.
**Citation:** Standard metric
**Output:** 0.0 - 1.0
**When to use:** Partial credit for structured outputs

---

## Span/NER Metrics

### span_exact_match
**Description:** Exact boundary and label match for spans.
**Citation:** Standard NER metric
**Output:** 1.0 (match) or 0.0
**When to use:** Strict NER evaluation

### iou
**Description:** Intersection over Union for span boundaries.
**Citation:** Standard metric (from computer vision)
**Output:** 0.0 - 1.0
**When to use:** Partial overlap credit

### partial_match
**Description:** Partial credit for overlapping spans.
**Citation:** SemEval NER evaluation
**Output:** 0.0 - 1.0
**When to use:** Lenient span evaluation

### boundary_accuracy
**Description:** Separate evaluation of start/end boundaries.
**Citation:** Standard NER metric
**Output:** 0.0 - 1.0
**When to use:** Boundary error analysis

---

## Hierarchical Metrics

### hierarchical_f1
**Description:** F1 accounting for hierarchical relationships.
**Citation:** Kiritchenko et al. (2005). Functional annotation of genes.
**Output:** 0.0 - 1.0
**When to use:** Taxonomy classification

### path_accuracy
**Description:** Accuracy of full taxonomy path prediction.
**Citation:** Standard metric
**Output:** 0.0 - 1.0
**When to use:** Multi-level classification

### lca_accuracy
**Description:** Lowest Common Ancestor distance.
**Citation:** Standard metric
**Output:** 0.0 - 1.0
**When to use:** Hierarchical error severity

---

## Metric Selection Guide

### By Answer Type

| Answer Type | Recommended Metrics |
|-------------|-------------------|
| Binary (Yes/No) | exact_match, accuracy, f1, cohen_kappa |
| Single Choice | exact_match, accuracy, confusion_matrix |
| Multiple Choice | jaccard, hamming_loss, subset_accuracy |
| Rating (1-5) | weighted_kappa, mae, spearman_correlation |
| Short Text | exact_match, edit_distance, token_f1 |
| Long Text | bleu, rouge, bertscore, coherence |
| Summary | rouge, summac_zs, qags, factcc (English) |
| Span/NER | span_exact_match, iou, partial_match |
| Taxonomy | hierarchical_f1, path_accuracy |
| JSON/Structured | json_accuracy, schema_validation |

### By Evaluation Goal

| Goal | Metrics |
|------|---------|
| Exact correctness | exact_match, accuracy |
| Semantic meaning | bertscore, moverscore, semantic_similarity |
| Factual accuracy | summac_zs, qags, factcc (English) |
| Text quality | bleu, rouge, coherence, meteor |
| Annotator agreement | cohen_kappa, fleiss_kappa |
| Ranking quality | ndcg, map, spearman_correlation |

---

## German Legal Domain Notes

All metrics support German text. For best results:

- BERTScore defaults to multilingual cased BERT with the German baseline, and every semantic metric reads the stored, cased text; MoverScore defaults to multilingual BERT and records its model explicitly.
- **coherence**, **qags**: German models (spaCy `de_core_news_md`, German question generation and answering)
- **summac_zs**: multilingual NLI model; **factcc**: trained on English only, unreliable on German
- **bleu/rouge**: Language-agnostic, work well with German

Example German legal text metrics:
```python
# BERTScore with German
bertscore(candidate, reference, lang="de")

# MoverScore with German corpora
# references and hypotheses must each contain multiple diverse documents.
computer.compute_moverscore(references, hypotheses)
```

---

## Dependencies

Required packages for each metric category:

```
# Lexical
nltk>=3.8.1
sacrebleu>=2.4.0
rouge-score>=0.1.2

# Semantic
bert-score>=0.3.13
sentence-transformers>=2.2.2
POT>=0.9.6.post1  # MoverScore transport; original moverscore is test-only

# Factuality (pinned checkpoints baked into the worker image)
transformers>=4.57.6
spacy>=3.8.0

# Statistics
scipy>=1.10.0
scikit-learn>=1.2.0
statsmodels>=0.14.0
```

---

## Error Handling

All metrics follow the "no fallback" principle:
- Empty inputs raise `ValueError`
- Missing dependencies raise `RuntimeError`
- Invalid parameters raise `ValueError`

Errors are explicit and informative for debugging.
