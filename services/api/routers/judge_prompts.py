"""Read-only judge prompts for the project page's Prompts card.

``GET /api/judge-prompts/rubric-requirements`` serves the prompts the
Bewertungsbogen judge (``llm_judge_rubric``) uses for a sheet whose steps
list requirements (generated sheets, and sheets edited to carry them). Such
a sheet is graded per requirement, and that lane owns its prompts: the
grading template stored in the project's config is not used for it (it
applies to sheets without requirements, and to every sheet when the config
sets ``rubric_score_unit`` to ``step``). ``units`` maps the requirement unit
(``binary`` is the default, ``bullet`` the three-level status) to system
prompt and closing rules; ``paths_rule`` is the one rule in both that a sheet
without other solution paths does not get.

The texts are the platform's own: the worker code writes them to
``shared/rubric_requirement_prompts.json`` and the judge reads the same
source, so the preview never drifts from what grades. Extension packages
serve the prompts of their own judges under the same prefix.
"""

from typing import Any, Dict

from fastapi import APIRouter, Depends

from auth_module import require_user
from auth_module.models import User as AuthUser

router = APIRouter(prefix="/api/judge-prompts", tags=["evaluation"])


@router.get("/rubric-requirements")
def get_rubric_requirement_prompts(
    current_user: AuthUser = Depends(require_user),
) -> Dict[str, Any]:
    """System prompts and closing rules of the per-requirement rubric judge."""
    from rubric_judge_prompts import requirement_judge_prompts

    return requirement_judge_prompts()
