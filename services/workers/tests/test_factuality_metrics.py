"""FactCC, SummaC-ZS, QAGS and Coherence compute what their papers define.

Each metric is checked against a reference its authors published or an
example worked by hand from the paper:

- FactCC: the model card example of the Hugging Face port of the authors'
  checkpoint (``manueldeprada/FactCC``), called exactly as the card calls it;
- SummaC-ZS: the two scores printed in the README of the authors' package
  (tingofurro/summac), reproduced with the paper's ``vitc`` model;
- QAGS: the answer F1 and question filter of the authors' ``qa_utils.py``,
  on hand-made inputs, and the full German pipeline on legal pairs;
- Coherence: the entity grid of Table 2 in Guinaudeau and Strube (2013), whose
  projection weights are worked out by hand below, and the paper's
  discrimination of a text from its sentence permutations.

The real models run here; the worker image bakes every pinned revision
(services/workers/Dockerfile.base) and runs with HF_HUB_OFFLINE=1.
docs/development/factuality-metrics.md describes the methods.
"""

import random

import pytest
import torch
from ml_evaluation.backends import (
    entity_graph_impl,
    factcc_impl,
    hf_models,
    qags_impl,
    summac_impl,
)
from ml_evaluation.sample_evaluator import (
    NO_PASS_RULE_METRICS,
    RAW_TEXT_METRICS,
    SampleEvaluator,
)
from ml_evaluation.text_units import detect_language, split_sentences

REFERENCE_DE = (
    "Der Käufer K hat gegen den Verkäufer V einen Anspruch auf Übergabe und "
    "Übereignung der Kaufsache gemäß § 433 Abs. 1 S. 1 BGB. Der Kaufvertrag wurde "
    "am Montag in München wirksam geschlossen. Der Kaufpreis beträgt 500 Euro."
)
CONSISTENT_DE = (
    "K kann von V nach § 433 I 1 BGB verlangen, dass V ihm die Sache übergibt und "
    "das Eigentum verschafft. Der Vertrag wurde am Montag in München geschlossen. "
    "K muss 500 Euro zahlen."
)
CONTRADICTION_DE = (
    "K hat gegen V keinen Anspruch, da der Kaufvertrag nach § 142 Abs. 1 BGB "
    "nichtig ist. Der Vertrag wurde am Freitag in Hamburg geschlossen. Der "
    "Kaufpreis beträgt 900 Euro."
)

FACTUALITY = ("factcc", "summac_zs", "qags", "coherence")


@pytest.fixture(autouse=True, scope="class")
def _one_metric_s_models_at_a_time():
    """The tests call the backends directly, past the dispatcher's release;
    without this one xdist worker would hold every model of the file at
    once, several GB next to the other workers in the 6 GB test runner (the
    OOM killer took it there)."""
    yield
    hf_models.release()


# ---------------------------------------------------------------------------
# Language check and sentence splitting
# ---------------------------------------------------------------------------


class TestTextUnits:
    def test_detects_german_and_english_legal_text(self):
        assert detect_language(REFERENCE_DE) == "de"
        assert detect_language(
            "Smith v. Acme Corp: Judge Miller held that the claim of the plaintiff is barred."
        ) == "en"

    def test_words_shared_by_both_languages_do_not_count_as_english(self):
        assert detect_language("Was K an V und an M zahlt, ist nicht offen.") == "de"

    def test_undecided_without_enough_function_words(self):
        assert detect_language("K gegen V") is None
        assert detect_language("Kaufvertrag gemäß § 433 BGB") is None

    def test_german_legal_abbreviations_do_not_end_sentences(self):
        text = (
            "A. Anspruch des K aus § 280 Abs. 1 BGB\n"
            "Fraglich ist, ob gem. § 280 Abs. 1 S. 1 BGB ein Anspruch besteht. "
            "Dies setzt ein Schuldverhältnis i.S.d. § 241 BGB voraus. "
            "Der Vertrag ist nach § 138 BGB i.V.m. Art. 2 Abs. 1 GG nichtig, vgl. Rn. 12 ff."
        )
        assert split_sentences(text, "de") == [
            "A. Anspruch des K aus § 280 Abs. 1 BGB",
            "Fraglich ist, ob gem. § 280 Abs. 1 S. 1 BGB ein Anspruch besteht.",
            "Dies setzt ein Schuldverhältnis i.S.d. § 241 BGB voraus.",
            "Der Vertrag ist nach § 138 BGB i.V.m. Art. 2 Abs. 1 GG nichtig, vgl. Rn. 12 ff.",
        ]

    def test_unknown_language_is_refused(self):
        with pytest.raises(ValueError, match="No sentence splitter"):
            split_sentences("Bonjour.", "fr")


# ---------------------------------------------------------------------------
# FactCC (Kryściński et al., 2020)
# ---------------------------------------------------------------------------

# The example of the manueldeprada/FactCC model card.
CARD_TEXT = (
    'The US has "passed the peak" on new coronavirus cases, the White House reported. '
    "They predict that some states would reopen this month.\n"
    "The US has over 637,000 confirmed Covid-19 cases and over 30,826 deaths, the "
    "highest for any country in the world."
)
CARD_WRONG = "The pandemic has almost not affected the US"
CARD_RIGHT = "The US has over 637,000 confirmed Covid-19 cases."


def _card_call(text, claim):
    """The model card's call: P(CORRECT) and the predicted label."""
    tokenizer, model = hf_models.sequence_classifier(factcc_impl.MODEL, factcc_impl.REVISION)
    inputs = tokenizer(
        text, claim, max_length=512, padding="max_length", truncation="only_first",
        return_tensors="pt",
    )
    with torch.no_grad():
        logits = model(**inputs).logits
    label = model.config.id2label[int(logits.argmax(dim=1))]
    return float(torch.softmax(logits, dim=-1)[0, model.config.label2id["CORRECT"]]), label


class TestFactCC:
    def test_model_card_example(self):
        """The card prints INCORRECT for its wrong summary; the score is the
        card call's P(CORRECT), not the probability of the other class."""
        reference, label = _card_call(CARD_TEXT, CARD_WRONG)
        assert label == "INCORRECT"
        result = factcc_impl.compute(CARD_TEXT, CARD_WRONG, {})
        assert result["value"] == pytest.approx(reference, abs=1e-6)
        assert result["value"] < 0.01

        reference, label = _card_call(CARD_TEXT, CARD_RIGHT)
        assert label == "CORRECT"
        assert factcc_impl.compute(CARD_TEXT, CARD_RIGHT, {})["value"] == pytest.approx(
            reference, abs=1e-6
        )
        assert reference > 0.99

    def test_score_is_the_mean_over_claim_sentences(self):
        result = factcc_impl.compute(CARD_TEXT, f"{CARD_RIGHT} {CARD_WRONG}.", {})
        right = _card_call(CARD_TEXT, CARD_RIGHT)[0]
        wrong = _card_call(CARD_TEXT, f"{CARD_WRONG}.")[0]
        assert [s["p_correct"] for s in result["details"]["sentences"]] == pytest.approx(
            [right, wrong], abs=1e-6
        )
        assert result["value"] == pytest.approx((right + wrong) / 2, abs=1e-6)
        assert result["details"]["languages"] == {"reference": "en", "prediction": "en"}
        assert result["details"]["warning"] is None

    def test_long_source_is_cut_not_the_claim(self):
        """A source past 512 tokens is cut (only_first); scoring never fails."""
        source = " ".join(["The court heard many witnesses about that night."] * 80) + " " + CARD_TEXT
        result = factcc_impl.compute(source, CARD_RIGHT, {})
        assert result["details"]["source_truncated"] is True
        assert result["details"]["source_tokens"] > 512
        assert 0.0 <= result["value"] <= 1.0

    def test_long_prediction_does_not_crash(self):
        """The former implementation crashed on predictions over 509 tokens."""
        prediction = " ".join([CARD_RIGHT] * 60)
        result = factcc_impl.compute(CARD_TEXT, prediction, {})
        assert result["details"]["sentence_count"] == 60
        assert result["value"] > 0.99

    def test_german_text_runs_with_a_warning(self):
        """FactCC is not refused on German text, but the result says that the
        English model's score is unreliable there and names SummaC-ZS."""
        result = factcc_impl.compute(REFERENCE_DE, CONSISTENT_DE, {})
        assert result["details"]["languages"] == {"reference": "de", "prediction": "de"}
        assert "summac_zs" in result["details"]["warning"]
        assert result["details"]["sentence_count"] == 3
        assert 0.0 <= result["value"] <= 1.0


# ---------------------------------------------------------------------------
# SummaC-ZS (Laban et al., 2022)
# ---------------------------------------------------------------------------

README_DOCUMENT = """Scientists are studying Mars to learn about the Red Planet and find landing sites for future missions.
One possible site, known as Arcadia Planitia, is covered instrange sinuous features.
The shapes could be signs that the area is actually made of glaciers, which are large masses of slow-moving ice.
Arcadia Planitia is in Mars' northern lowlands."""
README_SUMMARY_1 = (
    "There are strange shape patterns on Arcadia Planitia. The shapes could indicate the area "
    "might be made of glaciers. This makes Arcadia Planitia ideal for future missions."
)
README_SUMMARY_2 = (
    "There are strange shape patterns on Arcadia Planitia. The shapes could indicate the area "
    "might be made of glaciers."
)


class TestSummaCZS:
    def test_reproduces_the_upstream_readme_scores(self):
        """tingofurro/summac README: SummaCZS(granularity="sentence",
        model_name="vitc") prints 0.582 and 0.877."""
        first = summac_impl.compute(README_DOCUMENT, README_SUMMARY_1, {"model_name": "vitc"})
        second = summac_impl.compute(README_DOCUMENT, README_SUMMARY_2, {"model_name": "vitc"})
        assert round(first["value"], 3) == 0.582
        assert round(second["value"], 3) == 0.877

    def test_score_is_mean_of_max_entailment_minus_max_contradiction(self):
        result = summac_impl.compute(README_DOCUMENT, README_SUMMARY_1, {"model_name": "vitc"})
        rows = result["details"]["sentences"]
        assert [r["score"] for r in rows] == pytest.approx(
            [r["entailment"] - r["contradiction"] for r in rows]
        )
        assert result["value"] == pytest.approx(sum(r["score"] for r in rows) / len(rows))

    def test_german_consistent_and_contradicting_answers(self):
        consistent = summac_impl.compute(REFERENCE_DE, CONSISTENT_DE, {})
        contradiction = summac_impl.compute(REFERENCE_DE, CONTRADICTION_DE, {})
        assert consistent["value"] > 0.5
        assert contradiction["value"] < -0.5
        assert consistent["details"]["model"] == summac_impl.MODELS["mdeberta-xnli"][0]
        assert consistent["details"]["sentence_languages"] == {
            "reference": "de",
            "prediction": "de",
        }

    def test_source_keeps_its_first_hundred_sentences(self):
        source = " ".join(f"Der Zeuge Nummer {i} hat am Abend nichts gesehen." for i in range(120))
        result = summac_impl.compute(source, "Der Zeuge Nummer 3 hat nichts gesehen.", {})
        details = result["details"]
        assert details["reference_sentences"] == 120
        assert details["reference_sentences_used"] == summac_impl.MAX_DOC_SENTS
        assert details["reference_truncated"] is True

    def test_short_sentences_are_dropped_and_an_empty_side_is_an_error(self):
        with pytest.raises(ValueError, match="no prediction sentence"):
            summac_impl.compute(REFERENCE_DE, "Ja. Nein.", {})

    def test_batching_by_length_keeps_every_pair_score(self, monkeypatch):
        """Pairs are batched by token length to save padding; scoring each
        pair alone, without any padding, gives the same result."""
        batched = summac_impl.compute(README_DOCUMENT, README_SUMMARY_2, {"model_name": "vitc"})
        monkeypatch.setattr(summac_impl, "BATCH_SIZE", 1)
        alone = summac_impl.compute(README_DOCUMENT, README_SUMMARY_2, {"model_name": "vitc"})
        assert batched["value"] == pytest.approx(alone["value"], abs=1e-5)
        assert [r["score"] for r in batched["details"]["sentences"]] == pytest.approx(
            [r["score"] for r in alone["details"]["sentences"]], abs=1e-5
        )

    def test_unknown_model_is_refused(self):
        with pytest.raises(ValueError, match="Unknown SummaC-ZS model"):
            summac_impl.compute(REFERENCE_DE, CONSISTENT_DE, {"model_name": "roberta"})


# ---------------------------------------------------------------------------
# QAGS (Wang et al., 2020)
# ---------------------------------------------------------------------------


class TestQAGSAnswerSimilarity:
    @pytest.mark.parametrize(
        "reference, prediction, expected",
        [
            ("500 Euro", "500 Euro", 1.0),
            ("der Kaufvertrag", "Kaufvertrag.", 1.0),  # articles and punctuation
            # [am, montag, in, münchen] vs [montag]: P = 1, R = 1/4, F1 = 0.4.
            ("am Montag in München", "Montag", 0.4),
            ("", "", 1.0),  # both "no answer"
            ("", "Hamburg", 0.0),
            ("München", "Hamburg", 0.0),
        ],
    )
    def test_squad_f1_with_german_normalisation(self, reference, prediction, expected):
        assert qags_impl.answer_f1(reference, prediction) == pytest.approx(expected)

    def test_normalisation_follows_mlqa_german(self):
        assert qags_impl.normalize_answer("Der Anspruch aus § 433 BGB!") == "anspruch aus 433 bgb"

    def test_counts_repeated_tokens_as_a_multiset(self):
        # [k, und, k] vs [k]: one shared token, P = 1, R = 1/3, F1 = 0.5.
        assert qags_impl.answer_f1("K und K", "K") == pytest.approx(0.5)


class TestQAGSQuestionFilter:
    def test_filter_qsts(self):
        """qa_utils.filter_qsts with act_anss: drop questions the QA model
        cannot answer from the prediction, sort by probability, cut after the
        first '?', drop those without '?', duplicates and fewer than three
        tokens."""
        generated = [
            ("Wo wurde der Vertrag geschlossen? Und wann", -0.5),
            ("Wann wurde der Vertrag geschlossen?", -0.2),
            ("Wo wurde der Vertrag geschlossen?", -0.6),  # duplicate after the cut
            ("Wer zahlt?", -0.1),  # two tokens
            ("Der Vertrag wurde geschlossen", -0.3),  # no question mark
            ("Wie hoch ist der Kaufpreis?", -0.4),  # unanswerable on the prediction
        ]
        answers = ["München", "Montag", "München", "K", "Montag", ""]
        questions, n_clean = qags_impl.filter_questions(generated, answers, random.Random(0))
        assert questions[:2] == [
            "Wann wurde der Vertrag geschlossen?",
            "Wo wurde der Vertrag geschlossen?",
        ]
        assert n_clean == 2

    def test_too_few_questions_are_filled_at_random_from_all_generated(self):
        generated = [(f"Frage Nummer {i} ohne Zeichen", -float(i)) for i in range(30)]
        questions, n_clean = qags_impl.filter_questions(
            generated, ["x"] * 30, random.Random(qags_impl.SEED)
        )
        assert n_clean == 0
        assert len(questions) == qags_impl.N_QUESTIONS
        assert set(questions) <= {q for q, _ in generated}


class TestQAGSPipeline:
    def test_answer_candidates_are_ten_entities_and_noun_chunks(self):
        nlp = hf_models.spacy_german()
        candidates, distinct = qags_impl.answer_candidates(
            nlp, CONTRADICTION_DE, random.Random(0)
        )
        assert len(candidates) == qags_impl.N_ANSWERS
        for text, start, end in candidates:
            assert CONTRADICTION_DE[start:end] == text
        assert distinct >= 5

    def test_long_prediction_is_read_in_a_window_around_the_answer(self):
        from transformers import AutoTokenizer

        tokenizer = AutoTokenizer.from_pretrained(qags_impl.QG_MODEL, revision=qags_impl.QG_REVISION)
        filler = " ".join(["Fraglich ist, ob K gegen V einen Anspruch auf Schadensersatz hat."] * 60)
        text = f"{filler} Im Ergebnis zahlt V an K 500 Euro. {filler}"
        start = text.index("500 Euro")
        window, windowed = qags_impl.qg_input(tokenizer, text, start, start + len("500 Euro"))
        assert windowed is True
        assert "<hl> 500 Euro <hl>" in window
        assert len(tokenizer(window)["input_ids"]) <= qags_impl.QG_MAX_INPUT

    def test_window_keeps_every_sentence_that_fits(self, monkeypatch):
        """Seven four-word sentences, the answer in the middle one, room for
        five: the window is the five sentences around the answer."""

        class WordTokenizer:
            def __call__(self, text):
                return {"input_ids": text.split()}

        monkeypatch.setattr(qags_impl, "QG_MAX_INPUT", 5 * 4 + 2)
        names = ["eins", "zwei", "drei", "vier", "fünf", "sechs", "sieben"]
        text = " ".join(f"Das ist Satz {name}." for name in names)
        start = text.index("vier")
        window, windowed = qags_impl.qg_input(WordTokenizer(), text, start, start + len("vier"))
        assert windowed is True
        assert window == (
            "Das ist Satz zwei. Das ist Satz drei. Das ist Satz <hl> vier <hl>. "
            "Das ist Satz fünf. Das ist Satz sechs."
        )

    def test_a_repeated_input_is_generated_once(self):
        """A short prediction has fewer than ten candidates, so they repeat.
        Beam search is deterministic, so a repeated input gets the questions
        of its first occurrence instead of a second search (several seconds
        each on a CPU), and the list keeps every repetition in input order."""

        class Tokenizer:
            def __call__(self, text, **kwargs):
                return {"input_ids": torch.tensor([[len(text)]])}

            def decode(self, sequence, skip_special_tokens):
                return f"Frage {int(sequence[0])}?"

        class Model:
            calls = []

            def generate(self, input_ids, **kwargs):
                self.calls.append(int(input_ids[0][0]))
                n = kwargs["num_return_sequences"]
                return type("Output", (), {
                    "sequences": torch.full((n, 1), int(input_ids[0][0])),
                    "sequences_scores": torch.full((n,), -float(input_ids[0][0])),
                })()

        model = Model()
        inputs = ["aa", "bbb", "aa", "aa", "c"]
        questions = qags_impl.generate_questions(Tokenizer(), model, inputs)

        assert model.calls == [2, 3, 1]
        n = qags_impl.N_BEAMS
        assert questions == (
            [("Frage 2?", -2.0)] * n + [("Frage 3?", -3.0)] * n
            + [("Frage 2?", -2.0)] * (2 * n) + [("Frage 1?", -1.0)] * n
        )

    @pytest.mark.timeout(1800)
    def test_german_pairs(self):
        """A consistent German answer scores far above a contradicting one,
        and the reference itself scores 1. The run is reproducible."""
        consistent = qags_impl.compute(REFERENCE_DE, CONSISTENT_DE, {})
        contradiction = qags_impl.compute(REFERENCE_DE, CONTRADICTION_DE, {})
        identical = qags_impl.compute(REFERENCE_DE, REFERENCE_DE, {})
        assert consistent["value"] > 0.6
        assert contradiction["value"] < 0.3
        assert identical["value"] == pytest.approx(1.0)
        details = contradiction["details"]
        assert len(details["questions"]) == qags_impl.N_QUESTIONS
        assert details["questions_generated"] == qags_impl.N_ANSWERS * qags_impl.N_BEAMS
        assert details["qg_model"] == qags_impl.QG_MODEL
        assert details["qa_revision"] == qags_impl.QA_REVISION
        assert details["languages"] == {"reference": "de", "prediction": "de"}
        assert qags_impl.compute(REFERENCE_DE, CONTRADICTION_DE, {})["value"] == contradiction["value"]


# ---------------------------------------------------------------------------
# Coherence: entity graph (Guinaudeau and Strube, 2013)
# ---------------------------------------------------------------------------

# Table 2 of the paper (entity grid of a DUC 2003 summary), as
# entity -> {sentence index: role}. Sentences s1..s4 are 0..3.
TABLE_2 = {
    "e1": {0: "S"}, "e2": {0: "X"},
    "e3": {1: "X"}, "e4": {1: "S"}, "e5": {1: "X", 2: "X"}, "e6": {1: "O"}, "e7": {1: "X"},
    "e8": {2: "X"}, "e9": {2: "S", 3: "S"}, "e10": {2: "X"}, "e11": {2: "S"},
    "e12": {2: "X", 3: "S"}, "e13": {2: "O"}, "e14": {2: "X"},
    "e15": {3: "X"}, "e16": {3: "O"},
}

NEWS_DE = (
    "Die Bundesregierung hat am Mittwoch ein neues Klimaschutzprogramm beschlossen. "
    "Das Programm sieht höhere Abgaben auf Kohlendioxid vor. "
    "Die Abgaben sollen ab dem kommenden Jahr schrittweise steigen. "
    "Mit den Einnahmen will die Regierung den Strompreis senken. "
    "Der Strompreis gilt in Deutschland als einer der höchsten in Europa. "
    "Verbraucherschützer begrüßten die Senkung. "
    "Sie fordern aber zusätzliche Entlastungen für Pendler. "
    "Pendler müssten wegen der Abgaben mehr für Benzin bezahlen. "
    "Die Opposition kritisierte das Programm als unzureichend. "
    "Nach Ansicht der Opposition reicht es nicht, um die Klimaziele zu erreichen."
)


class TestCoherence:
    def test_table_2_of_the_paper(self):
        """Shared entities of Table 2: e5 (X in s2 and s3), e9 (S in s3 and
        s4) and e12 (X in s3, S in s4). P_Acc with distance: 1*1/1 + 3*3/1 +
        1*3/1 = 13 over N = 4 sentences = 3.25, on two edges (s2->s3,
        s3->s4), as Figure 1(e) of the paper draws them."""
        value, edges = entity_graph_impl.local_coherence(TABLE_2, 4)
        assert value == pytest.approx(13 / 4)
        assert edges == 2

    def test_distance_divides_the_weight(self):
        grid = {"vertrag": {0: "S", 2: "O"}}
        value, _ = entity_graph_impl.local_coherence(grid, 3)
        assert value == pytest.approx(3 * 2 / 2 / 3)

    def test_roles_from_the_german_parser(self):
        nlp = hf_models.spacy_german()
        docs = list(nlp.pipe([
            "Der Käufer verlangt vom Verkäufer die Übergabe der Sache.",
            "K und V schließen einen Kaufvertrag.",
            "Der Vertrag wurde von V angefochten.",
            "V hilft dem Käufer.",
        ]))
        grid = entity_graph_impl.entity_grid(docs)
        assert grid["käufer"] == {0: "S", 3: "O"}
        assert grid["übergabe"] == {0: "O"}
        assert grid["verkäufer"] == {0: "X"}
        assert grid["k"] == {1: "S"}
        assert grid["v"] == {1: "S", 2: "X", 3: "S"}  # coordination; passive agent is X
        assert grid["kaufvertrag"] == {1: "O"}
        assert grid["vertrag"] == {2: "S"}

    def test_original_order_beats_sentence_permutations(self):
        """The paper's discrimination task: the original text scores above
        its random sentence permutations (P_Acc with distance: 0.889 on
        news text in Table 3)."""
        sentences = split_sentences(NEWS_DE, "de")
        original = entity_graph_impl.compute(NEWS_DE, {})["value"]
        rng = random.Random(1)
        wins = 0
        for _ in range(40):
            order = sentences[:]
            rng.shuffle(order)
            wins += original > entity_graph_impl.compute("\n".join(order), {})["value"]
        assert wins >= 36

    def test_unrelated_sentences_score_zero_and_details_name_the_method(self):
        result = entity_graph_impl.compute(
            "Das Wetter in München ist sonnig. Man nehme drei Eier. Quanten sind klein.", {}
        )
        assert result["value"] == 0.0
        assert result["details"]["edge_count"] == 0
        assert "Guinaudeau and Strube" in result["details"]["method"]
        assert result["details"]["spacy_model"].startswith("de_core_news_md-")

    def test_one_sentence_is_an_error(self):
        with pytest.raises(ValueError, match="at least two"):
            entity_graph_impl.compute("Der Vertrag ist wirksam.", {})

    def test_english_text_runs_with_a_warning(self):
        result = entity_graph_impl.compute(
            "The court dismissed the claim. The claim was filed by the buyer.", {}
        )
        assert result["details"]["language"] == "en"
        assert result["details"]["warning"] == entity_graph_impl.ENGLISH_WARNING

    def test_long_text_is_read_whole(self):
        text = " ".join([NEWS_DE] * 15)
        result = entity_graph_impl.compute(text, {})
        assert result["details"]["sentence_count"] == 150


# ---------------------------------------------------------------------------
# Wiring into the evaluator
# ---------------------------------------------------------------------------


class TestEvaluatorWiring:
    def test_text_as_stored_and_no_pass_rule(self):
        for metric in FACTUALITY:
            assert metric in RAW_TEXT_METRICS
            assert metric in NO_PASS_RULE_METRICS

    def test_handlers_receive_the_cased_text(self, monkeypatch):
        seen = []

        def fake(metric_name, reference, prediction, parameters):
            seen.append((metric_name, reference, prediction))
            return {"value": 0.5, "method": metric_name, "details": {}, "error": None}

        from ml_evaluation.metrics import factuality

        monkeypatch.setattr(factuality, "compute", fake)
        evaluator = SampleEvaluator("wiring", {"answer": {"type": "long_text"}}, {})
        result = evaluator.evaluate_sample(
            task_id="t",
            field_name="answer",
            ground_truth=REFERENCE_DE,
            prediction=CONSISTENT_DE,
            metrics_to_compute=list(FACTUALITY),
            annotation_id="a",
        )
        assert {m for m, _, _ in seen} == set(FACTUALITY)
        assert all(r == REFERENCE_DE and p == CONSISTENT_DE for _, r, p in seen)
        assert result["passed"] is None

    def test_coherence_is_reference_free(self):
        from metric_filters import is_reference_free

        assert is_reference_free("coherence")
        assert not is_reference_free("summac_zs")

    def test_a_failure_is_an_error_row_with_its_cause(self):
        evaluator = SampleEvaluator("wiring", {"answer": {"type": "long_text"}}, {})
        result = evaluator.evaluate_sample(
            task_id="t",
            field_name="answer",
            ground_truth=REFERENCE_DE,
            prediction="Ja.",
            metrics_to_compute=["coherence"],
            annotation_id="a",
        )
        assert result["metrics"]["coherence"] is None
        assert result["passed"] is False
        assert "at least two" in result["error_message"]

    @pytest.mark.parametrize("fails", [False, True])
    def test_models_are_released_after_each_metric(self, monkeypatch, fails):
        """A fork holds one metric's models at a time, also after a failure;
        the spaCy pipeline stays cached."""
        from ml_evaluation.metrics import factuality

        def fake(reference, prediction, parameters):
            hf_models.cached(("classifier", "fake", "rev"), object)
            if fails:
                raise ValueError("no score")
            return {"value": 0.1, "details": {}}

        monkeypatch.setattr(summac_impl, "compute", fake)
        hf_models.spacy_german()
        if fails:
            with pytest.raises(ValueError, match="no score"):
                factuality.compute("summac_zs", REFERENCE_DE, CONSISTENT_DE, {})
        else:
            assert factuality.compute("summac_zs", REFERENCE_DE, CONSISTENT_DE, {})["value"] == 0.1
        assert [key[0] for key in hf_models._cache] == ["spacy"]

    def test_one_fork_per_pod_computes_a_neural_metric(self, tmp_path, monkeypatch):
        """While one process holds the models lock, another cannot take it;
        afterwards it can."""
        import subprocess
        import sys

        monkeypatch.setattr(hf_models, "LOCK_PATH", str(tmp_path / "models.lock"))
        probe = (
            "import fcntl, sys\n"
            "handle = open(sys.argv[1], 'a')\n"
            "try:\n"
            "    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "except BlockingIOError:\n"
            "    sys.exit(3)\n"
        )

        def other_fork() -> int:
            return subprocess.run([sys.executable, "-c", probe, hf_models.LOCK_PATH]).returncode

        with hf_models.exclusive("summac_zs"):
            assert other_fork() == 3
        assert other_fork() == 0

    def test_onnx_hosts_refuse(self, monkeypatch):
        monkeypatch.setenv("BENGER_USE_ONNX", "1")
        monkeypatch.delenv("BENGER_USE_PYTORCH", raising=False)
        with pytest.raises(hf_models.MetricUnavailable, match="No substitute score"):
            factcc_impl.compute(CARD_TEXT, CARD_RIGHT, {})
