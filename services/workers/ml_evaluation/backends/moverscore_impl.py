"""Zhao et al. (2019), complete ``moverscore.py`` algorithm with POT transport.

Oracle: AIPHES/emnlp19-moverscore@0459a3b3, not the simplified v2 algorithm.
See docs/development/moverscore.md for model and corpus provenance.
"""

import os
import platform
import string
from collections import Counter, defaultdict
from hashlib import file_digest
from math import log
from pathlib import Path

import numpy as np

DEFAULT_MODEL = "bert-base-multilingual-uncased"
DEFAULT_REVISION = "7cbf9a625e29989f6b9c6c2fa68234c304f7e38f"
REFERENCE_COMMIT = "0459a3b3b3bd73baa0cc515a355228ee5a2887e0"
IS_ARM64 = platform.machine().lower() in ("arm64", "aarch64")


class MoverScoreComputer:
    """Native contextual BERT, final-five-layer min/mean/max and IDF WMD.

    ``authors-mnli-bert`` loads the authors' original release checkpoint from
    BENGER_MOVERSCORE_MNLI_PATH. Other model ids/paths must describe BERT.
    No pooled embedding or ONNX substitution is allowed.
    """

    def __init__(self, model_name=DEFAULT_MODEL, *, revision=None, device="cpu", use_onnx=False):
        if IS_ARM64 or use_onnx:
            raise RuntimeError(
                "Faithful MoverScore requires native PyTorch on x86_64; "
                "ARM/ONNX execution is not validated. No alternative metric was used."
            )
        self.model_name = model_name
        self.revision = revision or (DEFAULT_REVISION if model_name == DEFAULT_MODEL else None)
        self.device = device
        self.checkpoint_sha256 = None
        self._model = None
        self._tokenizer = None

    def _load(self):
        if self._model is not None:
            return
        from transformers import BertModel

        self._load_tokenizer()
        self._model = BertModel.from_pretrained(
            self._model_path, config=self._config, attn_implementation="eager", **self._model_options
        ).to(self.device).eval()

    def _load_tokenizer(self):
        if self._tokenizer is not None:
            return
        from transformers import BertConfig, BertTokenizer

        path = self.model_name
        options = {"revision": self.revision} if self.revision else {}
        if path == "authors-mnli-bert":
            path = os.environ.get("BENGER_MOVERSCORE_MNLI_PATH")
            if not path or not Path(path, "pytorch_model.bin").is_file():
                raise RuntimeError(
                    "authors-mnli-bert requires the original 0.6 MNLI_BERT.zip "
                    "checkpoint extracted at BENGER_MOVERSCORE_MNLI_PATH."
                )
        self._config = BertConfig.from_pretrained(path, **options)
        if self._config.model_type != "bert":
            raise ValueError("MoverScore supports BERT checkpoints only")
        resolved = getattr(self._config, "_commit_hash", None)
        if self.revision is None and resolved:
            self.revision = resolved
            options["revision"] = resolved
        if Path(path).is_dir():
            for filename in ("model.safetensors", "pytorch_model.bin"):
                checkpoint = Path(path, filename)
                if checkpoint.is_file():
                    with checkpoint.open("rb") as stream:
                        self.checkpoint_sha256 = file_digest(stream, "sha256").hexdigest()
                    break
        self._model_path, self._model_options = path, options
        # The reference lowercases and, through BERT's basic tokenizer, strips
        # accents ("gemäß" -> "gemaß"); the uncased default was trained so.
        self._tokenizer = BertTokenizer.from_pretrained(path, do_lower_case=True, **options)

    def _tokens(self, text):
        limit = self._config.max_position_embeddings - 2
        return ["[CLS]", *self._leading_tokens(text, limit), "[SEP]"]

    def _leading_tokens(self, text, limit):
        """``tokenize(text)[:limit]`` without tokenizing all of a long text.

        BERT's tokenizer splits on whitespace before anything else, and every
        later step (lower-casing, accent stripping, punctuation and CJK
        splitting, WordPiece) works within one whitespace-separated word. A
        prefix cut at a space therefore tokenizes to exactly the leading
        tokens of the whole text, so once such a prefix yields ``limit``
        tokens, those are the ones the reference keeps. Only the first 510
        tokens are scored, while a ZJS answer runs to tens of thousands of
        characters and the run's IDF corpus pools every answer.
        """
        size = 8 * limit
        while size < len(text):
            cut = text.rfind(" ", 0, size)
            if cut > 0:
                tokens = self._tokenizer.tokenize(text[:cut])
                if len(tokens) >= limit:
                    return tokens[:limit]
            size *= 2
        return self._tokenizer.tokenize(text)[:limit]

    def get_idf_dict(self, texts):
        """Reference log((N+1)/(document_frequency+1)), separately per side."""
        self._load_tokenizer()
        counts = Counter()
        for text in texts:
            counts.update(set(self._tokenizer.convert_tokens_to_ids(self._tokens(text))))
        unseen = log(len(texts) + 1)
        result = defaultdict(lambda: unseen)
        result.update({token: log((len(texts) + 1) / (count + 1)) for token, count in counts.items()})
        return result

    def _embed(self, texts, idf):
        import torch

        tokens = [self._tokens(text) for text in texts]
        width = max(map(len, tokens))
        ids = torch.full((len(texts), width), self._tokenizer.pad_token_id, dtype=torch.long)
        mask = torch.zeros_like(ids)
        weights = torch.zeros((len(texts), width), dtype=torch.float32)
        for i, sentence in enumerate(tokens):
            values = self._tokenizer.convert_tokens_to_ids(sentence)
            ids[i, :len(values)] = torch.tensor(values)
            mask[i, :len(values)] = 1
            weights[i, :len(values)] = torch.tensor([idf[value] for value in values])
        with torch.no_grad():
            states = self._model(
                ids.to(self.device), attention_mask=mask.to(self.device), output_hidden_states=True
            ).hidden_states
            # The old BertModel returns transformer layers only, without
            # the input embedding state. Take the same final five layers.
            layers = torch.stack(states[-5:])
            layers = layers / torch.norm(layers, dim=-1, keepdim=True)
            embedding = torch.cat((layers.min(0).values, layers.mean(0), layers.max(0).values), -1)
        return tokens, embedding, weights

    @staticmethod
    def _ngrams(tokens, embeddings, weights, n_gram, remove_subwords, stop_words):
        import torch

        ids = [i for i, token in enumerate(tokens)
               if token not in string.punctuation and token not in stop_words
               and not (remove_subwords and "##" in token)]
        # [CLS]/[SEP] occur in every document, so their IDF is zero.
        if all(tokens[i] in ("[CLS]", "[SEP]") for i in ids):
            raise ValueError(
                "MoverScore text has no tokens left after removing punctuation, "
                "stop words and subwords"
            )
        n = min(n_gram, len(ids))
        vectors, masses = [], []
        for start in range(len(ids) - n + 1):
            window = ids[start:start + n]
            mass = weights[window].sum()
            scale = (weights[window] / (mass + 0.00001)).unsqueeze(-1).to(embeddings.device)
            vectors.append((scale * embeddings[window]).sum(0))
            masses.append(mass.item())
        return torch.stack(vectors), np.array(masses, dtype=np.float64)

    @staticmethod
    def _transport(reference, hypothesis, costs):
        """pyemd's default extra-mass penalty, including reference epsilon.

        The original normalizes with +1e-5, leaving slightly unequal masses.
        POT requires balanced histograms, so a dummy node receives precisely
        the surplus at pyemd's default penalty (the maximum ground cost).
        """
        import ot

        a = reference / (reference.sum() + 0.00001)
        b = hypothesis / (hypothesis.sum() + 0.00001)
        if not a.any() or not b.any():
            raise ValueError(
                "MoverScore IDF corpus has no positive token mass. Score a "
                "batch with at least two diverse documents per side."
            )
        difference = a.sum() - b.sum()
        if difference != 0:
            a = np.append(a, max(0., -difference))
            b = np.append(b, max(0., difference))
            expanded = np.full((len(a), len(b)), costs.max(), dtype=np.float64)
            expanded[:-1, :-1] = costs
            expanded[-1, -1] = 0
            costs = expanded
        return float(ot.emd2(a, b, np.ascontiguousarray(costs), numItermax=1000000))

    def compute_moverscore(self, references, hypotheses, n_gram=1, remove_subwords=True,
                          stop_words=(), *, batch_size=16, idf_context=None):
        """Score paired texts, with IDF fitted to the complete paired lists.

        A cell scored alone must pass its run's frozen ``idf_context``.
        """
        if len(references) != len(hypotheses):
            raise ValueError("References and hypotheses must have same length")
        if isinstance(n_gram, bool) or not isinstance(n_gram, int) or n_gram < 1:
            raise ValueError("n_gram must be a positive integer")
        if not isinstance(remove_subwords, bool):
            raise TypeError("remove_subwords must be a boolean")
        if any(not isinstance(text, str) or not text.strip() for text in [*references, *hypotheses]):
            raise ValueError("MoverScore requires non-empty reference and hypothesis texts")
        if batch_size < 1:
            raise ValueError("batch_size must be positive")
        if not references:
            return []
        self._load()
        if idf_context is not None:
            if (idf_context["model_name"] != self.model_name or idf_context["revision"] != self.revision
                    or idf_context.get("checkpoint_sha256") != self.checkpoint_sha256):
                raise ValueError("MoverScore IDF corpus model does not match the embedding model")
            def restore(side):
                record = idf_context[side]
                result = defaultdict(lambda: log(record["documents"] + 1))
                result.update({int(k): v for k, v in record["weights"].items()})
                return result
            ref_idf, hyp_idf = restore("reference"), restore("hypothesis")
        else:
            ref_idf, hyp_idf = self.get_idf_dict(references), self.get_idf_dict(hypotheses)
        import torch

        scores = []
        for start in range(0, len(references), batch_size):
            ref_tokens, ref_embeddings, ref_weights = self._embed(references[start:start + batch_size], ref_idf)
            hyp_tokens, hyp_embeddings, hyp_weights = self._embed(hypotheses[start:start + batch_size], hyp_idf)
            for i, (ref, hyp) in enumerate(zip(ref_tokens, hyp_tokens)):
                x, a = self._ngrams(ref, ref_embeddings[i], ref_weights[i], n_gram, remove_subwords, stop_words)
                y, b = self._ngrams(hyp, hyp_embeddings[i], hyp_weights[i], n_gram, remove_subwords, stop_words)
                raw = torch.cat((x, y), 0)
                raw = raw / (torch.norm(raw, dim=-1, keepdim=True) + 0.000001)
                norms = raw.pow(2).sum(1)
                costs = (norms[:, None] + norms[None, :] - 2 * raw @ raw.T).clamp(min=0)
                costs = costs.double().cpu().numpy()
                a = np.pad(a, (0, len(b)))
                b = np.pad(b, (len(x), 0))
                scores.append(1 - self._transport(a, b, costs))
        return scores
