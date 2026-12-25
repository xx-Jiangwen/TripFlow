"""宿主轻量行程规划器。

以确定性参数归一化、并行检索、有限修订循环直接替代 LangGraph 图。这里保留
宿主依赖的 pause/resume 协议，但 checkpoint 只保存一次规划请求的原始输入，
不再模拟节点级恢复。
"""

from __future__ import annotations

import asyncio
import copy
import logging
import time
import uuid
from collections.abc import Mapping
from typing import Any

from src.agent.travel_state import coerce_travel_state
from src.llm import LLM
from src.models import (
    Itinerary,
    ParamResult,
    ParsedConstraint,
    TaskOutcome,
    TaskReport,
)
from src.progress import init_progress, set_step_active, set_step_done
from src.state import LockedItem, TravelState
from src.validation import (
    REASK_FIELDS,
    Remedy,
    dominant_remedy,
    normalize_costs,
    strip_unconfirmed_booking_items,
    useful_retrieval_nodes,
    validate_itinerary,
)

from . import config
from .params import merge_state_constraints, normalize_constraints
from .plan_agent import plan_agent
from .result import PlannerResult
from .retrieval import (
    ATTRACTION_BRANCH,
    GUIDE_BRANCH,
    PlannerRetriever,
    RetrievalBundle,
)

logger = logging.getLogger("tripflow")
# 旧 orchestrator 曾是 tripflow logger 的导入期配置点。它被移除后仍需保留
# 同一日志级别与默认 handler，避免所有现有 INFO 诊断在升级后静默消失。
logger.setLevel(logging.INFO)
if not logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(
        logging.Formatter("[%(asctime)s] [%(name)s] %(message)s", datefmt="%H:%M:%S"),
    )
    logger.addHandler(_handler)

# 与旧 InMemorySaver 一样属于进程内状态；worker 重启后会自然消失，宿主据此
# 捕获 PlannerCheckpointMissing 并回退 fresh run。
_CHECKPOINTS: dict[str, dict[str, Any]] = {}

_FIELD_LABELS = {
    "days": "出行天数",
    "start_date": "出发日期",
    "budget_cny": "预算",
    "dest": "目的地",
}


class PlannerCheckpointMissing(Exception):
    """进程内 planner checkpoint 不存在（例如进程已重启）。"""


def clear_planner_checkpoints() -> None:
    """清空进程内 checkpoint；主要用于测试与受控的运行时重置。"""

    _CHECKPOINTS.clear()


def _copy(value: Any) -> Any:
    try:
        return copy.deepcopy(value)
    except Exception:  # noqa: BLE001 - in-memory test doubles may not be copyable
        return value


def _locked_items(
    travel_state: TravelState | Mapping[str, Any] | None,
) -> list[LockedItem] | None:
    if travel_state is None:
        return None
    if isinstance(travel_state, TravelState):
        return list(travel_state.locked_items)
    if not isinstance(travel_state, Mapping):
        raise TypeError(f"unsupported travel_state type: {type(travel_state).__name__}")
    raw_locks = travel_state.get("locked_items")
    if raw_locks is None:
        return []
    if not isinstance(raw_locks, (list, tuple)):
        raise TypeError("travel_state.locked_items 必须是列表")
    return [
        item if isinstance(item, LockedItem) else LockedItem.model_validate(item)
        for item in raw_locks
    ]


def _reask_fields(report_errors: list) -> list[str]:
    fields: list[str] = []
    for issue in report_errors:
        for field in REASK_FIELDS.get(getattr(issue, "code", ""), ()):
            if field not in fields:
                fields.append(field)
    return fields


def _validation_entry(
    round_index: int,
    raw,
    delivered,
    *,
    stripped: list[str],
    cost_fixed: list[str],
) -> dict[str, Any]:
    return {
        "round": round_index,
        "passed": delivered.passed,
        "codes": delivered.by_code(),
        "error_codes": sorted({issue.code for issue in delivered.errors}),
        "detected_codes": raw.by_code(),
        "stripped": list(stripped),
        "cost_fixed": list(cost_fixed),
    }


class HostTripPlanner:
    """单城与多城共用的宿主 planner。"""

    def __init__(
        self,
        disable_thinking: bool = False,
        *,
        llm: Any = None,
        provider_factory: Any = None,
        guide_search: Any = None,
    ):
        self.disable_thinking = disable_thinking
        self.llm = llm
        self.retriever = PlannerRetriever(
            provider_factory=provider_factory,
            guide_search=guide_search,
        )

    def _llm(self) -> Any:
        return self.llm or LLM(disable_thinking=self.disable_thinking)

    @staticmethod
    def _base_result(
        *,
        rid: str,
        query: str,
        param_result: ParamResult | None,
        itinerary: Itinerary | None,
        errors: list[str],
        travel_state: TravelState | None,
        parsed: ParsedConstraint | None,
        validation_history: list[dict],
        retrieval_reports: list[TaskReport],
    ) -> PlannerResult:
        return PlannerResult(
            request_id=rid,
            raw_query=query,
            param_result=param_result,
            itinerary=itinerary,
            errors=errors,
            travel_state=travel_state,
            parsed=parsed,
            validation_history=validation_history,
            retrieval_reports=retrieval_reports,
        )

    @staticmethod
    def _finish_step(rid: str, step: int, text: str) -> None:
        try:
            set_step_done(rid, step, text)
        except Exception:  # noqa: BLE001 - progress telemetry must not fail planning
            logger.debug("[planner] failed to update progress step %s", step)

    def _postprocess_and_validate(
        self,
        *,
        rid: str,
        itinerary: Itinerary,
        parsed: ParsedConstraint,
        locks: list[dict] | None,
        retrieval_reports: list[TaskReport],
        round_index: int,
    ) -> tuple[Any, dict[str, Any]]:
        # 先验证模型原始输出，保留“它本来编了什么”的证据；再执行确定性兜底，
        # 并以修正后的交付物复核结果。这样既不让伪机酒到达用户，也不误报为
        # 未解决的校验错误。
        raw = validate_itinerary(
            itinerary,
            expected_days=parsed.days,
            budget_cny=parsed.budget_cny,
            locks=locks,
            retrieval=retrieval_reports,
        )
        stripped = strip_unconfirmed_booking_items(itinerary)
        if stripped:
            logger.warning(
                "[%s] 移除未确认的机酒条目 %d 项: %s",
                rid, len(stripped), "; ".join(stripped[:3]),
            )
        cost_fixed = normalize_costs(itinerary)
        if cost_fixed:
            logger.warning(
                "[%s] 修正账目 %d 项: %s",
                rid, len(cost_fixed), "; ".join(cost_fixed[:3]),
            )
        delivered = validate_itinerary(
            itinerary,
            expected_days=parsed.days,
            budget_cny=parsed.budget_cny,
            locks=locks,
            retrieval=retrieval_reports,
        )
        return delivered, _validation_entry(
            round_index,
            raw,
            delivered,
            stripped=stripped,
            cost_fixed=cost_fixed,
        )

    @staticmethod
    def _incomplete_from_report(
        *,
        rid: str,
        query: str,
        params: dict,
        itinerary: Itinerary,
        report,
        errors: list[str],
        travel_state: TravelState | None,
        parsed: ParsedConstraint,
        validation_history: list[dict],
        retrieval_reports: list[TaskReport],
    ) -> PlannerResult:
        fields = _reask_fields(report.errors)
        labels = "、".join(_FIELD_LABELS.get(field, field) for field in fields)
        reply = (
            f"这个行程还差一点信息才能定下来：请告诉我{labels}。"
            if labels else "这个行程还有关键信息没确定，能否补充一下具体要求？"
        )
        primary = next(
            (field for field in ("dest", "days", "start_date", "budget_cny") if field in fields),
            fields[0] if fields else None,
        )
        itinerary.status = "partial"
        for issue in report.errors:
            if issue.message not in errors:
                errors.append(issue.message)
        return HostTripPlanner._base_result(
            rid=rid,
            query=query,
            param_result=ParamResult(
                params=params,
                complete=False,
                reply=reply,
                field=primary,
                options=[],
            ),
            itinerary=itinerary,
            errors=errors,
            travel_state=travel_state,
            parsed=parsed,
            validation_history=validation_history,
            retrieval_reports=retrieval_reports,
        )

    async def _execute(
        self,
        query: str,
        *,
        context: str | None,
        accumulated_params: dict | None,
        previous_itinerary: Itinerary | None,
        user_id: Any,
        session_id: Any,
        request_id: str,
        travel_state: TravelState | Mapping[str, Any] | str | bytes | bytearray | None,
        skip_transport: bool,
        thread_id: str | None,
    ) -> PlannerResult:
        # skip_transport 只为接入期调用签名兼容；宿主 planner 永不查询机酒。
        del user_id, session_id, skip_transport
        travel_state = coerce_travel_state(travel_state)
        rid = request_id
        init_progress(rid)
        baseline = time.perf_counter()
        set_step_active(rid, 0, "正在归一化出行约束")

        effective_params = merge_state_constraints(accumulated_params, travel_state)
        parsed, param = normalize_constraints(effective_params)
        if parsed is None:
            self._finish_step(rid, 0, param.reply or "等待补充行程参数")
            return self._base_result(
                rid=rid,
                query=query,
                param_result=param,
                itinerary=None,
                errors=[],
                travel_state=travel_state,
                parsed=None,
                validation_history=[],
                retrieval_reports=[],
            )

        self._finish_step(
            rid, 0,
            f"目的地：{parsed.dest}，天数：{parsed.days}天，预算：{parsed.budget_cny or '未指定'}",
        )
        set_step_active(rid, 1, f"正在搜索 {parsed.dest} 的景点")
        set_step_active(rid, 2, f"正在检索 {parsed.dest} 的旅行攻略")
        retrieval = await self.retriever.retrieve(parsed, baseline=baseline)
        self._finish_step(
            rid, 1,
            f"找到 {len(retrieval.attractions)} 个景点"
            if retrieval.reports[0].status is TaskOutcome.OK else "景点检索未取得结果",
        )
        self._finish_step(
            rid, 2,
            f"找到 {len(retrieval.knowledge)} 条攻略"
            if retrieval.reports[1].status is TaskOutcome.OK else "攻略检索未取得结果",
        )

        searches = {"attractions": retrieval.attractions}
        knowledge = retrieval.knowledge
        reports = list(retrieval.reports)
        errors = list(retrieval.errors)
        locks = _locked_items(travel_state)
        lock_dicts = [lock.model_dump() for lock in locks] if locks else None
        llm = self._llm()
        planning_context = (
            f"用户原始请求：{query}"
            + (f"\n\n{context}" if context else "")
        )

        set_step_active(rid, 3, f"正在规划 {parsed.dest} {parsed.days} 天行程")
        try:
            itinerary = await plan_agent(
                llm,
                parsed,
                searches,
                knowledge,
                context=planning_context,
                previous_itinerary=previous_itinerary,
                locked_items=locks,
            )
        except Exception as exc:  # 与旧 plan_node 一致：传输错误也转为 error 结果
            logger.error("[%s] 行程生成失败: %s", rid, exc)
            message = f"行程规划失败: {exc}"
            itinerary = Itinerary(title="生成失败", status="error")
            report = validate_itinerary(
                itinerary,
                expected_days=parsed.days,
                budget_cny=parsed.budget_cny,
                locks=lock_dicts,
                retrieval=reports,
            )
            history = [_validation_entry(
                0, report, report, stripped=[], cost_fixed=[],
            )]
            errors.append(message)
            self._finish_step(rid, 3, f"行程生成失败：{exc}")
            return self._base_result(
                rid=rid,
                query=query,
                param_result=param,
                itinerary=itinerary,
                errors=errors,
                travel_state=travel_state,
                parsed=parsed,
                validation_history=history,
                retrieval_reports=reports,
            )

        validation_history: list[dict] = []
        revision_round = 0

        def partial(reason: str) -> PlannerResult:
            itinerary.status = "partial"
            if reason and reason not in errors:
                errors.append(reason)
            self._finish_step(rid, 3, reason or "已返回部分行程")
            return self._base_result(
                rid=rid,
                query=query,
                param_result=param,
                itinerary=itinerary,
                errors=errors,
                travel_state=travel_state,
                parsed=parsed,
                validation_history=validation_history,
                retrieval_reports=reports,
            )

        while True:
            try:
                report, entry = self._postprocess_and_validate(
                    rid=rid,
                    itinerary=itinerary,
                    parsed=parsed,
                    locks=lock_dicts,
                    retrieval_reports=reports,
                    round_index=revision_round,
                )
            except Exception as exc:  # noqa: BLE001 - validation must not crash planning
                logger.exception("[%s] 行程校验异常", rid)
                validation_history.append({
                    "round": revision_round,
                    "passed": False,
                    "codes": {},
                    "error_codes": [],
                    "detected_codes": {},
                    "stripped": [],
                    "validation_error": f"{type(exc).__name__}: {exc}",
                })
                return partial(f"行程校验失败: {exc}")

            validation_history.append(entry)
            if report.passed:
                break

            remedy = dominant_remedy(report)
            if remedy is Remedy.REASK:
                result = self._incomplete_from_report(
                    rid=rid,
                    query=query,
                    params=param.params,
                    itinerary=itinerary,
                    report=report,
                    errors=errors,
                    travel_state=travel_state,
                    parsed=parsed,
                    validation_history=validation_history,
                    retrieval_reports=reports,
                )
                self._finish_step(rid, 3, "需要补充行程信息")
                return result

            current_codes = set(entry["error_codes"])
            previous_codes = (
                set(validation_history[-2].get("error_codes") or [])
                if len(validation_history) > 1 else None
            )
            if revision_round >= config.MAX_REVISION_ROUNDS:
                return partial(f"已达修订上限({config.MAX_REVISION_ROUNDS}轮)，未解决: {', '.join(sorted(current_codes))}")
            if previous_codes is not None and current_codes == previous_codes:
                return partial(f"本轮问题与上一轮相同（无进展），未解决: {', '.join(sorted(current_codes))}")

            if remedy is Remedy.RETRIEVE:
                failed = set(useful_retrieval_nodes(reports, remedy))
                if not failed:
                    return partial(f"检索源已明确返回，无法通过重试解决: {', '.join(sorted(current_codes))}")
                retry = await self.retriever.retrieve(
                    parsed,
                    baseline=baseline,
                    only=failed,
                )
                reports.extend(retry.reports)
                errors.extend(retry.errors)
                if ATTRACTION_BRANCH in failed and not retry.reports[0].is_degraded:
                    searches["attractions"] = retry.attractions
                if GUIDE_BRANCH in failed:
                    guide_report = next(
                        (item for item in retry.reports if item.name == GUIDE_BRANCH),
                        None,
                    )
                    if guide_report is not None and not guide_report.is_degraded:
                        knowledge = retry.knowledge
                revision_round += 1
                set_step_active(rid, 3, "已补齐失败检索，正在重新规划")
                try:
                    regenerated = await plan_agent(
                        llm,
                        parsed,
                        searches,
                        knowledge,
                        context=planning_context,
                        previous_itinerary=previous_itinerary,
                        locked_items=locks,
                    )
                except Exception as exc:  # noqa: BLE001
                    return partial(f"重新检索后的行程规划失败: {exc}")
                itinerary = regenerated
                continue

            revision_round += 1
            set_step_active(rid, 3, f"正在进行定向修订（第{revision_round}轮）")
            try:
                revised = await plan_agent(
                    llm,
                    parsed,
                    searches,
                    knowledge,
                    context=planning_context,
                    previous_itinerary=previous_itinerary,
                    locked_items=locks,
                    issues=report.errors,
                    draft=itinerary,
                )
            except Exception as exc:  # noqa: BLE001 - keep the last complete draft
                return partial(f"行程修订失败: {exc}")
            itinerary = revised

        # 检索异常的降级状态必须如实传给宿主，即使行程本身通过了所有硬校验。
        if errors:
            itinerary.status = "partial"
        self._finish_step(
            rid, 3,
            f"已生成 {len(itinerary.days)} 天行程（{itinerary.status}）",
        )
        return self._base_result(
            rid=rid,
            query=query,
            param_result=param,
            itinerary=itinerary,
            errors=errors,
            travel_state=travel_state,
            parsed=parsed,
            validation_history=validation_history,
            retrieval_reports=reports,
        )

    @staticmethod
    def _checkpoint(
        *,
        query: str,
        accumulated_params: dict | None,
        previous_itinerary: Itinerary | None,
        travel_state: TravelState | None,
        context: str | None,
        user_id: Any,
        session_id: Any,
        request_id: str,
        skip_transport: bool,
    ) -> dict[str, Any]:
        return {
            "original_query": query,
            "query": query,
            "accumulated_params": _copy(accumulated_params),
            "previous_itinerary": _copy(previous_itinerary),
            "travel_state": _copy(travel_state),
            "context": context,
            "user_id": user_id,
            "session_id": session_id,
            "request_id": request_id,
            "skip_transport": skip_transport,
        }

    @staticmethod
    def _cleanup(thread_id: str | None) -> None:
        if thread_id:
            _CHECKPOINTS.pop(thread_id, None)

    async def run(
        self,
        query: str,
        context: str | None = None,
        accumulated_params: dict | None = None,
        previous_itinerary: Itinerary | None = None,
        user_id: Any = None,
        session_id: Any = None,
        request_id: str | None = None,
        travel_state: TravelState | Mapping[str, Any] | str | bytes | bytearray | None = None,
        skip_transport: bool = False,
        thread_id: str | None = None,
    ) -> PlannerResult:
        """执行一次完整规划；``thread_id`` 非空时保留可取消恢复的快照。"""

        rid = request_id or f"req_{uuid.uuid4().hex[:8]}"
        travel_state = coerce_travel_state(travel_state)
        if thread_id:
            _CHECKPOINTS[thread_id] = self._checkpoint(
                query=query,
                accumulated_params=accumulated_params,
                previous_itinerary=previous_itinerary,
                travel_state=travel_state,
                context=context,
                user_id=user_id,
                session_id=session_id,
                request_id=rid,
                skip_transport=skip_transport,
            )
        try:
            result = await self._execute(
                query,
                context=context,
                accumulated_params=accumulated_params,
                previous_itinerary=previous_itinerary,
                user_id=user_id,
                session_id=session_id,
                request_id=rid,
                travel_state=travel_state,
                skip_transport=skip_transport,
                thread_id=thread_id,
            )
        except asyncio.CancelledError:
            # 取消是暂停流程的一部分，checkpoint 留给 resume 使用。
            raise
        except BaseException:
            self._cleanup(thread_id)
            raise
        self._cleanup(thread_id)
        return result

    async def resume(
        self,
        *,
        thread_id: str,
        note: str | None = None,
        request_id: str | None = None,
    ) -> PlannerResult:
        """按原始请求/约束重跑，并把一条用户补充恰好追加一次。"""

        snapshot = _CHECKPOINTS.get(thread_id)
        if snapshot is None:
            raise PlannerCheckpointMissing(thread_id)
        snapshot = _copy(snapshot)
        base_query = str(snapshot.get("original_query") or snapshot.get("query") or "")
        effective_note = note if note is not None else snapshot.get("resume_note")
        resumed_query = base_query
        if effective_note:
            addition = f"用户补充：{effective_note}"
            if addition not in resumed_query:
                resumed_query = (
                    f"{resumed_query.rstrip()}\n{addition}"
                    if resumed_query.strip() else addition
                )
            snapshot["resume_note"] = effective_note
        rid = request_id or str(snapshot.get("request_id") or f"req_{uuid.uuid4().hex[:8]}")
        snapshot.update({"query": resumed_query, "request_id": rid})
        _CHECKPOINTS[thread_id] = snapshot
        try:
            result = await self._execute(
                resumed_query,
                context=snapshot.get("context"),
                accumulated_params=snapshot.get("accumulated_params"),
                previous_itinerary=snapshot.get("previous_itinerary"),
                user_id=snapshot.get("user_id"),
                session_id=snapshot.get("session_id"),
                request_id=rid,
                travel_state=snapshot.get("travel_state"),
                skip_transport=bool(snapshot.get("skip_transport", False)),
                thread_id=thread_id,
            )
        except asyncio.CancelledError:
            raise
        except BaseException:
            self._cleanup(thread_id)
            raise
        self._cleanup(thread_id)
        return result

