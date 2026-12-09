"""把运行结果渲染为可读报告与跨版本对比。

报告刻意同时展示质量与成本，且明确标注失败边界——只报好看的数字
会让评估失去意义。
"""

from pathlib import Path
from typing import Any

from evals.harness.runner import RunResult

# 指标方向：True 表示越大越好
_METRICS: list[tuple[str, str, bool]] = [
    ("ok", "场景通过", True),
    ("days_actual", "计划天数", True),
    ("total_cost", "总花费", True),
    ("cost_ratio", "花费/预算", True),
    ("attractions", "景点数", True),
    ("rag_relevant_sources", "攻略来源命中", True),
    ("elapsed_s", "耗时(s)", False),
    ("llm_calls", "模型调用数", False),
]


def _fmt(v: Any) -> str:
    if v is None:
        return "-"
    if isinstance(v, bool):
        return "PASS" if v else "FAIL"
    if isinstance(v, float):
        return f"{v:.3f}"
    return str(v)


def _fmt_types(r: RunResult) -> str:
    """行程条目类型摘要，如 ``poi×3 stay×2 transport×1``。

    只印类型不印来源，是因为这一列回答的是"系统替用户安排了什么"。
    未订机酒场景里 stay 条目挂着 ``search:mcp``——来源看起来完全可信，
    但它描述的是一家用户并没有订的酒店。放在汇总表里，这类越界一眼可见。
    """
    if not r.item_types:
        return "-"
    return " ".join(f"{k}×{v}" for k, v in sorted(r.item_types.items()))


def _fmt_retrieval(r: RunResult) -> str:
    """检索分支摘要：并行窗口 / 串行耗时之和 / 分支数与跳过数。

    ``并行窗口`` 小于 ``串行和`` 说明分支确实重叠执行；两者相等则说明
    检索实际是串行的（或只有一个分支），这是并行性是否生效的直接读数。
    """
    if not r.retrieval_branches:
        return "-"
    total = len(r.retrieval_branches)
    skipped = sum(1 for b in r.retrieval_branches if b["status"] == "skipped")
    degraded = sum(1 for b in r.retrieval_branches
                   if b["status"] in ("error", "timeout"))
    label = f"{r.retrieval_wall_s:.2f}/{r.retrieval_serial_sum_s:.2f}"
    if skipped:
        label += f" -{skipped}跳"
    if degraded:
        label += f" !{degraded}降级"
    return f"{label}({total}支)"


def render_table(results: list[RunResult]) -> str:
    header = ["场景", "阶段", "识别", "锁定召回", "天数", "花费/预算", "景点", "攻略命中", "校验", "修订", "检索", "类型", "用户回复", "耗时s", "LLM", "结果"]
    rows = [header]
    for r in results:
        cost = f"{_fmt(r.total_cost)}/{_fmt(r.budget_cny)}"
        rows.append([
            r.scenario_id,
            r.stage,
            _fmt(r.stage_detected),
            _fmt(r.lock_recall),
            f"{_fmt(r.days_requested)}→{_fmt(r.days_actual)}",
            cost,
            _fmt(r.attractions),
            f"{r.rag_relevant_sources}/{r.rag_chunks}",
            _fmt(r.scenario_validation_passed),
            _fmt(r.revision_rounds),
            _fmt_retrieval(r),
            # 条目类型（poi/stay/transport…）。与"来源"正交：一条 stay 挂着
            # search:* 也不代表用户订了它。未订机酒场景断言的就是这一列。
            _fmt_types(r),
            # 用户可见性：空回复是"该追问却没问"最直接的信号，
            # 放进汇总表才不会被"内部指标全绿"掩盖。
            "取消!" if r.silent_drop else ("空!" if r.failed_asking else ("有" if r.user_reply else "-")),
            _fmt(r.elapsed_s),
            _fmt(r.llm_calls),
            "PASS" if r.ok else "FAIL",
        ])

    widths = [max(len(row[i]) for row in rows) for i in range(len(header))]
    lines = []
    for idx, row in enumerate(rows):
        line = " | ".join(cell.ljust(widths[i]) for i, cell in enumerate(row))
        lines.append(line)
        if idx == 0:
            lines.append("-+-".join("-" * w for w in widths))
    return "\n".join(lines)


def render_details(results: list[RunResult]) -> str:
    """逐场景展开失败原因——失败边界比通过率更有信息量。"""
    lines = ["", "## 失败与问题明细", ""]
    for r in results:
        diverged = r.validation_passed != r.scenario_validation_passed
        # 兜底移除过的场景**必须**展开，哪怕最终全绿：它测的正是"模型编造了
        # 机酒"这件事，而移除之后所有判定口径都干净了。按"干净就跳过"筛掉它，
        # 报告上就只剩一个 PASS，读起来像这个场景什么都没测出来。
        had_fabrication = any(
            (h.get("detected_codes") or {}).get("fabricated_booking")
            for h in (r.validation_history or [])
        )
        if (r.ok and not r.errors and not r.scenario_issue_codes
                and not r.initial_issue_codes and not diverged and not had_fabrication):
            continue
        lines.append(f"### {r.scenario_id} ({'PASS' if r.ok else 'FAIL'})")
        # 用户可见输出优先打印：它是"系统内部一切正常、用户却收到空白"这类
        # 缺陷的唯一观测点。放在 errors 之前，因为用户先看到的是它。
        #
        # 但"空回复"只对**本该澄清**的场景是缺陷。``user_reply`` 观测的是澄清
        # 通道，而行程本身就是另一条用户可见通道——信息齐全、行程已生成时
        # 澄清回复为空是正常的。不加这个判据，一个 PASS 的场景会被印上"⚠ 空回复"，
        # 读起来像缺陷而实际不是（本场景正因此被误标过）。
        if r.user_reply:
            lines.append(f"- 用户收到: {r.user_reply!r}")
        elif r.days_actual:
            lines.append("- 用户收到: 行程已生成（澄清回复为空属正常）")
        else:
            lines.append("- 用户收到: ⚠ **空回复**（内部问题写进了日志，未面向用户）")
        if r.param_complete is False:
            lines.append("- 参数完整性: 不完整（应走澄清而非直接结束）")
        # 取消误判：参数可能已正确提取，却被整轮丢弃。这个信号必须显式打印，
        # 否则报告中只表现为"没有行程"——看起来像还没做完，而不是做错了。
        if r.cancelled and r.silent_drop:
            lines.append(
                "- ⚠ **本轮被判为取消旅行**：参数已齐全却无行程也无回复，"
                "整轮输入被丢弃（用户想改口时尤需核对是否误判）"
            )
        if r.item_types:
            lines.append(f"- 行程条目: {_fmt_types(r)}")
        # 机酒边界：模型编造了什么、被兜底移除了什么。**必须打印**——
        # 移除之后交付口径是干净的（`validation_passed=True`），若只看那一项，
        # "模型违反了边界"这件事在报告里完全不可见，场景会因为"看起来没问题"
        # 而被读成没测出东西。这与表里 `类型` 列配合：那列显示最终交付了什么，
        # 这一行显示它本来会交付什么。
        for h in (r.validation_history or []):
            detected = h.get("detected_codes") or {}
            if detected.get("fabricated_booking"):
                lines.append(
                    f"- 🚫 模型编造机酒（第{h.get('round')}轮检出，已移除）: "
                    f"{'; '.join(h.get('stripped') or []) or '（未记录明细）'}"
                )
        if r.error:
            lines.append(f"- 运行异常: {r.error}")
        for e in r.errors:
            if e != r.error:
                lines.append(f"- {e}")
        if r.scenario_issue_codes:
            codes = ", ".join(f"{k}×{v}" for k, v in sorted(r.scenario_issue_codes.items()))
            lines.append(f"- 校验问题(按场景真值): {codes}")
        if r.initial_issue_codes:
            codes = ", ".join(f"{k}×{v}" for k, v in sorted(r.initial_issue_codes.items()))
            lines.append(f"- 首轮校验问题: {codes}")
        # 两套口径不一致本身就是信号：流水线口径用系统自己识别出的锁定项，
        # 锁定漏识别时它会通过。只在发散时打印，避免正常情况下的噪声。
        if r.validation_passed != r.scenario_validation_passed:
            codes = ", ".join(f"{k}×{v}" for k, v in sorted(r.validation_issue_codes.items()))
            lines.append(
                f"- ⚠ 口径发散：流水线校验={_fmt(r.validation_passed)}"
                f"（{codes or '无问题'}），真值校验={_fmt(r.scenario_validation_passed)}"
                " —— 疑似锁定项识别不全"
            )
        if r.retrieval_branches:
            det = "; ".join(
                f"{b['name']}={b['status']}({b['n']})"
                + (f" {b['reason']}" if b["status"] in ("skipped", "error", "timeout") else "")
                for b in r.retrieval_branches
            )
            lines.append(f"- 检索分支: {det}")
        if r.rag_sources:
            lines.append(f"- 攻略来源: {', '.join(r.rag_sources)}")
        if r.item_sources:
            srcs = ", ".join(f"{k}={v}" for k, v in sorted(r.item_sources.items()))
            lines.append(f"- 行程来源分布: {srcs}")
        lines.append("")
    return "\n".join(lines)


def summarize(results: list[RunResult]) -> dict[str, Any]:
    n = len(results)
    passed = sum(1 for r in results if r.ok)
    revised = [r for r in results if r.revision_rounds > 0]
    converged = [r for r in revised if r.revision_converged]
    recalls = [r.lock_recall for r in results if r.lock_recall is not None]
    return {
        "scenarios": n,
        "passed": passed,
        "pass_rate": round(passed / n, 4) if n else 0.0,
        "avg_elapsed_s": round(sum(r.elapsed_s for r in results) / n, 3) if n else 0.0,
        "total_llm_calls": sum(r.llm_calls for r in results),
        "validation_pass_rate": round(
            sum(1 for r in results if r.scenario_validation_passed) / n, 4
        ) if n else 0.0,
        "stage_detection_accuracy": _stage_accuracy(results),
        "lock_recall_avg": round(sum(recalls) / len(recalls), 4) if recalls else None,
        "revision_attempted": len(revised),
        "revision_converged": len(converged),
        "revision_convergence_rate": round(len(converged) / len(revised), 4) if revised else None,
        "retrieval_overlap_rate": round(
            sum(1 for r in results if r.retrieval_overlap) / n, 4
        ) if n else None,
        # 比值指标必须同时给出分子分母：只印百分比时看不出分母是谁、
        # 样本有多少。判据里那处绝对门槛把 4/4 打成 0/4 时，报告只是把
        # 一个数字印小，没有任何异常提示——补上分母后，"几乎全无重叠"
        # 至少能和"样本太少"区分开。
        "retrieval_overlap_scenarios": sum(1 for r in results if r.retrieval_overlap),
        "retrieval_overlap_comparable": n,
        "retrieval_skipped_total": sum(
            sum(1 for b in r.retrieval_branches if b["status"] == "skipped")
            for r in results
        ),
    }


def _stage_accuracy(results: list[RunResult]) -> float | None:
    """阶段识别准确率：场景期望的阶段 vs 系统识别出的阶段。

    只统计场景显式声明了 ``expected_stage`` 的用例——并非所有场景都在测阶段识别，
    把没测的算进来会稀释这个指标。
    """
    comparable = [r for r in results if r.expected_stage]
    if not comparable:
        return None
    hits = sum(1 for r in comparable if r.expected_stage == r.stage_detected)
    return round(hits / len(comparable), 4)


def render_report(results: list[RunResult], baseline: dict | None = None) -> str:
    parts = [
        "# TripFlow Agent 离线评估报告",
        "",
        "> 模式：offline-scripted-llm（固定模型输出、固定工具数据、无网络）。",
        "> 本报告衡量**结构、路由、检索可追溯性与确定性约束**；",
        "> 生成质量必须在 live 模式下用真实模型评估，二者不可互相替代。",
        "",
        "## 总览",
        "",
    ]
    s = summarize(results)
    parts.append(f"- 场景数：{s['scenarios']}，通过：{s['passed']}（通过率 {s['pass_rate']:.0%}）")
    parts.append(f"- 校验通过率（按场景真值）：{s['validation_pass_rate']:.0%}")
    if s["stage_detection_accuracy"] is not None:
        parts.append(f"- 阶段识别准确率：{s['stage_detection_accuracy']:.0%}"
                     "（仅统计显式声明 expected_stage 的场景）")
    if s["lock_recall_avg"] is not None:
        parts.append(f"- 锁定项识别率：{s['lock_recall_avg']:.0%}（按 kind 比对）")
    if s["revision_attempted"]:
        parts.append(
            f"- 修订收敛：{s['revision_converged']}/{s['revision_attempted']}"
            f"（{s['revision_convergence_rate']:.0%}，仅统计触发过修订的场景）"
        )
    parts.append(f"- 平均耗时：{s['avg_elapsed_s']}s")
    parts.append(f"- 模型调用总数：{s['total_llm_calls']}")
    if s["retrieval_overlap_rate"] is not None:
        parts.append(
            f"- 检索并行验证：{s['retrieval_overlap_rate']:.0%} 的场景观测到分支窗口重叠"
            f"（{s['retrieval_overlap_scenarios']}/{s['retrieval_overlap_comparable']} 场景；"
            f"直接证据，非从耗时反推）"
        )
    if s["retrieval_skipped_total"]:
        parts.append(f"- 按阶段跳过的检索分支：{s['retrieval_skipped_total']} 个次")
    if baseline:
        parts.append("")
        parts.append("### 与基线对比")
        parts.append("")
        parts.append(f"- 基线通过率：{baseline.get('pass_rate', 0):.0%} → 当前 {s['pass_rate']:.0%}")
        parts.append(f"- 基线平均耗时：{baseline.get('avg_elapsed_s', 0)}s → 当前 {s['avg_elapsed_s']}s")
        parts.append(f"- 基线校验通过率：{baseline.get('validation_pass_rate', 0):.0%} → 当前 {s['validation_pass_rate']:.0%}")
    parts += ["", "## 逐场景结果", "", "```", render_table(results), "```"]
    parts.append(render_details(results))
    return "\n".join(parts)


def write_report(results: list[RunResult], out_path: Path, baseline: dict | None = None) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(render_report(results, baseline), encoding="utf-8")
