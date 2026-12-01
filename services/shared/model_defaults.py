"""Model defaults shared by the api and the workers.

``DEFAULT_JUDGE_MODEL_ID`` is the judge a config grades with when it names
none. The frontend pickers start on the same model
(``services/frontend/src/lib/modelDefaults.ts``, ``DEFAULT_MODEL_ID``), and a
Jest drift test fails if the two differ. A picker that shows one model while
the worker grades with another is the silent substitution this constant
exists to prevent: until 2026-09-14 the worker fell back to gpt-4o while every
picker showed gpt-5.4-mini.

Whatever id sits here must be an active, official row of the model catalog
(``services/shared/seeds/llm_models.yaml``).

``RUBRIC_JUDGE_MAX_TOKENS`` is the completion budget of the Bewertungsbogen
judge (``llm_judge_rubric``): the worker floors a default-tier
``max_tokens`` to it (``METRIC_MAX_TOKENS_FLOOR``), the metric registry
seeds new configs with it and the extended rubric lanes read it, so one
number governs every place that sets the budget. 32000 is measured, not
guessed: grading a submission against a hand-made sheet with 46 steps on
gpt-5-mini spent the ENTIRE 8000-token budget (6928 prompt + 8000
completion) without closing the JSON. Reasoning models bill
their thinking against the same completion budget, so the usable room for
~46 reasons is a fraction of the cap. The generator that writes these
sheets already runs at 32000; grading one is the same order of work. A cap
is not a spend: only emitted tokens are billed.

The other AI judges follow the same rule, so the budgets that used to be
hard-coded in the extension live here too:

- ``FALLOESUNG_JUDGE_MAX_TOKENS`` (``llm_judge_falloesung``): measured on
  gpt-5-mini, the judge spent 2830 completion tokens without margin notes and
  4015 with eight notes on a 373-character answer, past the old 4096 default,
  which then came back empty. 8000 leaves room for the thinking of a longer
  answer; the extension adds its margin-note headroom on top.
- ``FEEDBACK_JUDGE_MAX_TOKENS`` (``llm_judge_feedback``, the feedback call):
  the feedback has nine sections plus an exhaustive error table, and the
  reasoning models think inside the same budget. This is the budget the
  feedback judge used as its minimum.
- ``FEEDBACK_GRADING_MAX_TOKENS`` (``llm_judge_feedback``, the grading call):
  a short JSON object, still with thinking. The grading call is a second call
  of the same metric, so it has its own constant and no entry in
  ``METRIC_MAX_TOKENS_FLOOR`` (one floor per metric).
"""

DEFAULT_JUDGE_MODEL_ID = "gpt-5.4-mini"

RUBRIC_JUDGE_MAX_TOKENS = 32000

# Per-metric floors on a DEFAULT-tier max_tokens (see the module docstring
# and tasks._apply_metric_max_tokens_floor for the tier rule).
FALLOESUNG_JUDGE_MAX_TOKENS = 8000

FEEDBACK_JUDGE_MAX_TOKENS = 16000

FEEDBACK_GRADING_MAX_TOKENS = 6000

METRIC_MAX_TOKENS_FLOOR = {
    "llm_judge_rubric": RUBRIC_JUDGE_MAX_TOKENS,
    "llm_judge_falloesung": FALLOESUNG_JUDGE_MAX_TOKENS,
    "llm_judge_feedback": FEEDBACK_JUDGE_MAX_TOKENS,
}
