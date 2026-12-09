"""Factuality and coherence metric family: FactCC, SummaC-ZS, QAGS and
Coherence.

Each metric is a port of its paper's method, in its own backend module:

- ``factcc`` (Kryściński et al., 2020): backends/factcc_impl.py, an English
  checkpoint that runs on any text and flags non-English input;
- ``summac_zs`` (Laban et al., 2022): backends/summac_impl.py, multilingual NLI;
- ``qags`` (Wang et al., 2020): backends/qags_impl.py, German models;
- ``coherence``, the entity graph of Guinaudeau and Strube (2013):
  backends/entity_graph_impl.py, reads the prediction only.

All of them read the text exactly as it is stored (their handlers set
``wants_raw_values``): casing carries the information their models and
parsers use. docs/development/factuality-metrics.md describes each method,
its models, its limits and what earlier implementations computed instead.
"""

from __future__ import annotations

import platform
from typing import Any, Dict

#: The metric ids of this family, which ``compute`` dispatches.
FACTUALITY_METRIC_IDS = frozenset({"factcc", "summac_zs", "qags", "coherence"})


def compute(metric_name: str, reference: Any, prediction: Any, parameters: Dict[str, Any]) -> Dict[str, Any]:
    """The standard result dict ``{value, method, details, error}`` of one
    metric of this family. Raises when no score can be computed (an empty
    text, too few sentences, a host without PyTorch); the models of FactCC,
    SummaC-ZS and QAGS are released afterwards either way."""
    from ..backends import entity_graph_impl, factcc_impl, hf_models, qags_impl, summac_impl

    parameters = parameters or {}
    reference_text = "" if reference is None else str(reference)
    prediction_text = "" if prediction is None else str(prediction)
    neural = {"factcc": factcc_impl, "summac_zs": summac_impl, "qags": qags_impl}
    if metric_name in neural:
        # One neural metric per worker pod at a time, its models released
        # afterwards (hf_models docstring: memory).
        with hf_models.exclusive(metric_name):
            result = neural[metric_name].compute(reference_text, prediction_text, parameters)
    elif metric_name == "coherence":
        result = entity_graph_impl.compute(prediction_text, parameters)
    else:
        raise ValueError(f"Unknown factuality metric: {metric_name}")
    return {
        "value": float(result["value"]),
        "method": metric_name,
        "details": {**result["details"], "host_arch": platform.machine()},
        "error": None,
    }


__all__ = ["FACTUALITY_METRIC_IDS", "compute"]
