"""行程来源核验的唯一证据策略。

只有结构化景点检索报告能为 ``source="search:*"`` 作证。攻略知识是散文性
建议，机酒检索也不属于当前产品边界，因此都不能充当结构化事实证据。
"""

from __future__ import annotations

SEARCH_EVIDENCE_KINDS: frozenset[str] = frozenset({"attractions"})
SEARCH_EVIDENCE_BRANCHES: frozenset[str] = frozenset({"search_attractions"})


def is_search_evidence(report) -> bool:
    """报告是否为本次运行提供了可核实的结构化景点检索证据。"""

    name = getattr(report, "name", "")
    status = getattr(getattr(report, "status", None), "value", "")
    return (
        name in SEARCH_EVIDENCE_BRANCHES
        and status == "ok"
        and (getattr(report, "n_results", 0) or 0) > 0
    )

