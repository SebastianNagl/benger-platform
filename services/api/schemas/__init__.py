"""
Schemas package for BenGER API

Consolidates all Pydantic schema definitions
"""

from schemas.billing_schemas import (
    GradingUsageEventRead,
    InvoiceSummary,
    StudentSubscriptionRead,
    UsageSummary,
)
from schemas.lti_schemas import (
    LtiDeploymentCreate,
    LtiDeploymentRead,
    LtiGradeSyncRead,
    LtiRegistrationCreate,
    LtiRegistrationRead,
    LtiRegistrationUpdate,
    LtiResourceLinkRead,
    LtiToolConfigRead,
    LtiUserLinkRead,
)

__all__ = [
    # Billing schemas
    "StudentSubscriptionRead",
    "GradingUsageEventRead",
    "UsageSummary",
    "InvoiceSummary",
    # LTI 1.3 (Moodle integration) schemas
    "LtiRegistrationCreate",
    "LtiRegistrationUpdate",
    "LtiRegistrationRead",
    "LtiDeploymentCreate",
    "LtiDeploymentRead",
    "LtiResourceLinkRead",
    "LtiUserLinkRead",
    "LtiGradeSyncRead",
    "LtiToolConfigRead",
]
