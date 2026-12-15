"""
Pydantic schemas for evaluation system

Issue #763: Per-sample evaluation results and visualization dashboard
"""

from datetime import datetime
from typing import Any, Dict, List, Optional, Union

from pydantic import BaseModel


# The worker's persistence layer stores ground_truth / prediction as either
# the raw dict (when the answer type is structured — choices, span_selection)
# or a string (when it is free text; rows written before the worker kept the
# full text hold a 1,000 character cut, which the sample endpoints replace by
# the full text, see services/evaluation/full_sample_text.py). The metrics
# dict stores per-metric values that may be a flat float OR a richer object
# with the {value, method, details, error} audit shape (LLM judge /
# Falllösung). The schema accepts all of these to avoid 422-ing rows the
# frontend perfectly knows how to render.
MetricValue = Union[float, int, str, Dict[str, Any], None]


class SampleEvaluationResult(BaseModel):
    """Schema for individual sample evaluation result"""

    id: str
    evaluation_id: str
    task_id: str
    generation_id: Optional[str] = None
    # The model of the graded generation (None for a graded annotation), and
    # its name here.
    model_id: Optional[str] = None
    model_name: Optional[str] = None

    field_name: str
    answer_type: str

    ground_truth: Union[Dict[str, Any], str, None] = None
    prediction: Union[Dict[str, Any], str, None] = None
    # Set when the text shown is still a 1,000 character cut copy whose full
    # text could not be read back (see services/evaluation/full_sample_text.py).
    ground_truth_cut: bool = False
    prediction_cut: bool = False

    metrics: Dict[str, MetricValue]

    # None for a row without a pass rule (MoverScore, BERTScore): neither
    # passed nor failed.
    passed: Optional[bool] = None
    confidence_score: Optional[float] = None

    # A row with either set holds no grade: its judge call was cut off or
    # failed, or the pair could not be graded (``ungradeable``).
    error_type: Optional[str] = None
    error_message: Optional[str] = None
    processing_time_ms: Optional[int] = None
    created_at: datetime

    # Values an extension package adds to the row (hook
    # ``sample_row_annotations``), e.g. the extended grading review's
    # ``review_state``. Opaque to the platform; None when no package
    # answers for the row.
    extensions: Optional[Dict[str, Any]] = None

    class Config:
        from_attributes = True


class SampleEvaluationListResponse(BaseModel):
    """Paginated list of sample evaluation results"""

    items: List[SampleEvaluationResult]
    total: int
    page: int
    page_size: int
    has_next: bool


class MetricDistribution(BaseModel):
    """Distribution statistics for a metric"""

    metric_name: str
    mean: float
    median: float
    std: float
    min: float
    max: float
    quartiles: Dict[str, float]  # q1, q2 (median), q3
    histogram: Dict[str, int]  # bucket -> count


class ConfusionMatrix(BaseModel):
    """Confusion matrix for classification metrics"""

    field_name: str
    labels: List[str]
    matrix: List[List[int]]
    accuracy: float
    precision_per_class: Dict[str, float]
    recall_per_class: Dict[str, float]
    f1_per_class: Dict[str, float]


class ConfigValidationResult(BaseModel):
    """Result of validating generation_config and evaluation_config alignment"""

    valid: bool
    errors: List[str] = []
    warnings: List[str] = []

    # Field mapping validation
    generation_fields: List[str]
    evaluation_fields: List[str]
    matched_fields: List[str]
    missing_in_evaluation: List[str]
    missing_in_generation: List[str]

