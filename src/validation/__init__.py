"""确定性行程校验模块。

独立于 LLM：用代码检查可计算的硬约束，把"模型觉得没问题"替换为
"代码证明满足/违反"。Phase 4 的修订闭环和 Phase 6 的自动评分共用本模块。
"""

from src.validation.checks import (
    haversine_km,
    normalize_costs,
    strip_unconfirmed_booking_items,
    unconfirmed_booking_kind,
    validate_itinerary,
)
from src.validation.evidence import SEARCH_EVIDENCE_KINDS, is_search_evidence
from src.validation.issues import (
    REASK_FIELDS,
    REMEDY_BY_CODE,
    Remedy,
    Severity,
    ValidationIssue,
    ValidationReport,
    classify_remedy,
    dominant_remedy,
    useful_retrieval_nodes,
)

__all__ = [
    "REASK_FIELDS",
    "REMEDY_BY_CODE",
    "SEARCH_EVIDENCE_KINDS",
    "Remedy",
    "Severity",
    "ValidationIssue",
    "ValidationReport",
    "classify_remedy",
    "dominant_remedy",
    "useful_retrieval_nodes",
    "haversine_km",
    "is_search_evidence",
    "normalize_costs",
    "strip_unconfirmed_booking_items",
    "unconfirmed_booking_kind",
    "validate_itinerary",
]
