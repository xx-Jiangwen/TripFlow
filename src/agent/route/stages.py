"""Route itinerary construction stages extracted from AgentRunner."""

from __future__ import annotations

import asyncio
import copy
import dataclasses
import json
import logging
import time
import uuid
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from src.observability.trace import use_model_purpose
from src.plugin_host.outcome import Artifact, ToolOutcome, ToolStatus, failure
from src.plugin_host.runtime import new_artifact_id
from src.progress import cleanup_progress

from .. import events as ev
from ..guide_images import enrich_itinerary_guides
from ..route_itinerary import (
    HotelStay,
    city_params,
    city_request,
    compose_final_itinerary,
    hotel_stays,
    itinerary_anchor_keywords,
    merge_itineraries,
    resolve_plan,
)
from ..route_plan import RouteDraft
from ..route_tools import (
    classify,
    hotel_args,
    hotel_rows,
    resolve_hotel_tool,
    tool_plugin,
)
from ..subagents import DelegateSpec, SubAgentReport
from .queries import (
    ROUTE_PLUGIN_MIN_INTERVAL_S,
    ROUTE_RATE_LIMIT_RETRIES,
    _RoutePluginSchedule,
    _elapsed_ms,
    _itinerary_digest,
    _public_hotel_rows,
    _route_money,
    _route_today,
    route_rate_limit_message,
)

logger = logging.getLogger("tripflow")


def _stay_anchor_keyword(
    anchors: dict[str, str],
    stay: HotelStay,
) -> str:
    stay_key = f"{stay.city}|{stay.checkin}|{stay.checkout}"
    if stay_key in anchors:
        return anchors.get(stay_key, "")
    return anchors.get(stay.city, "")


class RouteStagesMixin:
    """Itinerary, attractions, hotel selection, and final itinerary stages."""

    _deps: Any

    async def _run_itinerary_hotel_stage(
        self,
        plan: Any,
        itinerary: Any,
        context: dict[str, Any],
        *,
        cfg: Any,
        parent_call_id: str,
        deadline: float | None = None,
        stays: list[HotelStay] | None = None,
        anchors: dict[str, str] | None = None,
        itinerary_artifact_id: str | None = None,
        route_artifact_id: str | None = None,
    ) -> tuple[Artifact | None, list[ev.AgentEvent], str]:
        """Query hotels for the confirmed itinerary's stays after the guide.

        Each city first uses one itinerary landmark as the check_hotel keyword,
        falling back to a city-only query when the keyword finds nothing.
        Failure in this stage never fails the itinerary itself.
        """
        if stays is None:
            stays = hotel_stays(plan)
        stays = list(stays)
        if not stays:
            return None, [], ""
        entries = await self._deps.mount_entries("transport", context.get("user_id"))
        hotel_tool = resolve_hotel_tool(entries)
        if hotel_tool is None:
            return None, [], ""
        if deadline is not None and time.monotonic() >= deadline:
            return None, [], "酒店查询因本轮时间不足未执行。"
        if anchors is None:
            anchors = itinerary_anchor_keywords(itinerary)
        else:
            anchors = dict(anchors)
        hotel_source = tool_plugin(hotel_tool)
        schedule = _RoutePluginSchedule(
            max_parallel=min(2, max(1, int(cfg.route_plugin_parallel))),
            min_interval_s=ROUTE_PLUGIN_MIN_INTERVAL_S,
        )
        steps = [{
            "step": 0,
            "name": "按行程景点查酒店",
            "desc": f"正在查询 {len(stays)} 个城市",
            "status": "active",
        }]
        events: list[ev.AgentEvent] = [(
            ev.PROGRESS,
            {"call_id": parent_call_id, "steps": copy.deepcopy(steps)},
        )]
        block_message: tuple[str, str] | None = None
        rate_limited = False
        any_demo = hotel_source == "flight-hotel-mock"
        failure_messages = {
            "empty": "未查到酒店",
            "error": "查询失败",
            "timeout": "查询超时",
            "auth": "需要先连接授权",
        }

        async def fetch(
            query_stay: dict[str, Any],
        ) -> tuple[str, list[dict[str, Any]], Any, str]:
            nonlocal block_message, rate_limited
            args = hotel_args(hotel_tool, query_stay)
            for attempt in range(ROUTE_RATE_LIMIT_RETRIES + 1):
                if block_message is not None:
                    return block_message[0], [], None, block_message[1]
                await schedule.wait_for_pause()
                async with schedule.semaphore:
                    await schedule.prepare_start()
                    if block_message is not None:
                        return block_message[0], [], None, block_message[1]
                    try:
                        outcome = await self._call_route_query(
                            hotel_tool,
                            args,
                            mount="transport",
                            context=context,
                        )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "[route] hotel query crashed: %s", type(exc).__name__,
                        )
                        return "error", [], None, "查询失败"
                if outcome.error_code == "rate_limited":
                    retry_after = outcome.extra.get("retry_after_s")
                    if (
                        isinstance(retry_after, bool)
                        or not isinstance(retry_after, (int, float))
                    ):
                        retry_after = None
                    schedule.pause(retry_after)
                    if attempt < ROUTE_RATE_LIMIT_RETRIES:
                        continue
                    rate_limited = True
                    return "error", [], outcome, route_rate_limit_message(hotel_source)
                if (
                    outcome.status is ToolStatus.NEEDS_AUTH
                    or outcome.error_code == "quota_exceeded"
                ):
                    status = (
                        "auth"
                        if outcome.status is ToolStatus.NEEDS_AUTH
                        else "error"
                    )
                    message = str(
                        outcome.summary
                        or (
                            "需要先连接授权"
                            if status == "auth"
                            else "查询额度已用完"
                        )
                    )
                    block_message = (status, message)
                    return status, [], outcome, message
                rows = hotel_rows(outcome, hotel_tool)
                status = classify(outcome, rows)
                if status == "ok" and not rows:
                    status = "empty"
                return (
                    status,
                    rows,
                    outcome,
                    failure_messages.get(status, "查询失败"),
                )
            raise AssertionError("unreachable hotel retry state")

        def empty_record(
            stay: Any,
            anchor: str,
            status: str,
            message: str,
        ) -> dict[str, Any]:
            return {
                "city": stay.city,
                "checkin": stay.checkin,
                "checkout": stay.checkout,
                "nights": stay.nights,
                "stayKey": f"{stay.city}|{stay.checkin}|{stay.checkout}",
                "status": status,
                "anchor": anchor,
                "anchor_matched": False,
                "anchor_fallback": False,
                "price_cny_per_night": None,
                "total_cny": None,
                "hotels": [],
                "message": message,
            }

        async def query_stay(index: int, stay: Any) -> dict[str, Any]:
            nonlocal any_demo
            city = stay.city
            anchor = _stay_anchor_keyword(anchors, stay)
            base = {
                "city": city,
                "checkin": stay.checkin,
                "checkout": stay.checkout,
            }
            anchor_matched = False
            anchor_fallback = False
            outcome: Any = None
            public: list[dict[str, Any]] = []
            median: int | float | None = None
            if anchor:
                status, rows, outcome, message = await fetch({
                    **base, "keyword": anchor,
                })
                public, median = _public_hotel_rows(rows)
                if status == "ok" and public:
                    anchor_matched = True
                elif status in {"empty", "ok"}:
                    anchor_fallback = True
                    status, rows, outcome, message = await fetch(base)
                    public, median = _public_hotel_rows(rows)
                    if status == "ok" and not public:
                        status = "empty"
                        message = failure_messages["empty"]
                else:
                    public, median = [], None
            else:
                status, rows, outcome, message = await fetch(base)
                public, median = _public_hotel_rows(rows)
                if status == "ok" and not public:
                    status = "empty"
                    message = failure_messages["empty"]
            if outcome is not None:
                outcome_artifact = getattr(outcome, "artifact", None)
                provenance = getattr(outcome_artifact, "provenance", None)
                if isinstance(provenance, dict) and provenance.get("demo"):
                    any_demo = True
            if status == "ok" and public:
                stay_key = f"{city}|{stay.checkin}|{stay.checkout}"
                hotels: list[dict[str, Any]] = []
                for row in public:
                    entry = {
                        **row,
                        "city": city,
                        "checkin": stay.checkin,
                        "checkout": stay.checkout,
                        "stayKey": stay_key,
                    }
                    if anchor_matched and anchor:
                        entry["anchor"] = anchor
                    hotels.append(entry)
                return {
                    "city": city,
                    "checkin": stay.checkin,
                    "checkout": stay.checkout,
                    "nights": stay.nights,
                    "stayKey": stay_key,
                    "status": "ok",
                    "anchor": anchor,
                    "anchor_matched": anchor_matched,
                    "anchor_fallback": anchor_fallback,
                    "price_cny_per_night": median,
                    "total_cny": (
                        _route_money(float(median) * stay.nights)
                        if median is not None else None
                    ),
                    "hotels": hotels,
                    "message": "",
                }
            status = "empty" if status == "ok" else status
            return empty_record(
                stay,
                anchor,
                status,
                message or failure_messages.get(status, "查询失败"),
            )

        timeout: float | None = None
        if deadline is not None:
            timeout = max(0.0, deadline - time.monotonic() - 0.5)
        tasks = {
            asyncio.create_task(query_stay(index, stay)): (index, stay)
            for index, stay in enumerate(stays)
        }
        results: dict[int, dict[str, Any]] = {}
        done, pending = await asyncio.wait(tasks, timeout=timeout)
        for task in done:
            index, stay = tasks[task]
            try:
                results[index] = task.result()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[route] hotel stage task failed: %s", type(exc).__name__,
                )
                results[index] = empty_record(
                    stay, _stay_anchor_keyword(anchors, stay), "error", "查询失败",
                )
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        stay_records: list[dict[str, Any]] = []
        for index, stay in enumerate(stays):
            results.setdefault(
                index,
                empty_record(
                    stay,
                    _stay_anchor_keyword(anchors, stay),
                    "timeout",
                    "查询超时",
                ),
            )
            stay_records.append(results[index])
        flat: list[dict[str, Any]] = []
        for record in stay_records:
            flat.extend(record["hotels"])
        ok_cities = sum(1 for record in stay_records if record["status"] == "ok")
        steps[0]["status"] = "done"
        steps[0]["desc"] = f"已查询 {len(stay_records)} 城，{ok_cities} 城有结果"
        events.append((
            ev.PROGRESS,
            {"call_id": parent_call_id, "steps": copy.deepcopy(steps)},
        ))
        notes = [
            "酒店价格为参考价，实时变动，以预订链接页为准。",
            "酒店优先按行程主要景点附近关键词查询，附近无结果时改为城市推荐。",
        ]
        staged = bool(itinerary_artifact_id)
        if staged:
            notes.append("请为每个住宿段选择 1 家酒店，确认后将结合机票、景点和酒店生成最终行程。")
        if any_demo:
            notes.append("演示数据 · 非真实报价，不可作为预订依据。")
        if rate_limited:
            notes.append(f"{route_rate_limit_message(hotel_source)}。")
        if block_message is not None:
            notes.append(f"酒店查询未完成：{block_message[1]}。")
        provenance = {
            "plugin": hotel_source,
            "tool": "recommend_hotels",
            "demo": any_demo,
            "fallback": False,
            "sources": [hotel_source],
        }
        if staged:
            provenance.update({
                "stage": "hotel_options",
                "itinerary_artifact_id": itinerary_artifact_id,
            })
            if isinstance(route_artifact_id, str) and route_artifact_id:
                provenance["route_artifact_id"] = route_artifact_id
        hotel_artifact = Artifact(
            id=new_artifact_id(),
            renderer="hotel-list",
            title="选择酒店" if staged else "行程酒店推荐",
            data={
                "stays": stay_records,
                "hotels": flat,
                "notes": notes,
                "generated_at": datetime.now(
                    ZoneInfo("Asia/Shanghai"),
                ).isoformat(timespec="seconds"),
            },
            provenance=provenance,
        )
        lines: list[str] = []
        for record in stay_records:
            if record["status"] == "ok":
                if record["anchor_matched"]:
                    near = f"靠近{record['anchor']}"
                elif record["anchor_fallback"]:
                    near = f"「{record['anchor']}」附近无结果，改按城市推荐"
                else:
                    near = "按城市推荐"
                lines.append(
                    f"{record['city']}：{near}，{len(record['hotels'])} 家",
                )
            else:
                lines.append(
                    f"{record['city']}：查询未成功（{record['message']}）",
                )
        digest = (
            "酒店推荐（已展示卡片，不要逐条复述价格与链接）："
            + "；".join(lines)
        )
        return hotel_artifact, events, digest

    async def _run_route_itinerary(
        self,
        spec: DelegateSpec,
        args: dict[str, Any],
        constraints: Any,
        context: dict[str, Any],
        parent_call_id: str,
        *,
        deadline: float | None = None,
        draft_only: bool = False,
    ) -> tuple[ToolOutcome, list[ev.AgentEvent]]:
        started = time.monotonic()
        emitted: list[ev.AgentEvent] = []
        plan, errors = resolve_plan(
            constraints, context.get("route_draft"), _route_today(context),
        )
        if plan is None:
            return failure(
                ToolStatus.ERROR,
                "多城行程约束有问题：" + "；".join(errors),
                code="bad_constraints",
                duration_ms=_elapsed_ms(started),
            ), emitted

        cfg = self._deps.load_config("trip_planner")
        segments = plan.segments()
        steps: list[dict[str, Any]] = [
            {
                "step": index,
                "name": segment.city,
                "desc": f"正在生成{segment.city}行程",
                "status": "pending",
            }
            for index, segment in enumerate(segments)
        ]
        last_published: str | None = None

        def publish_steps() -> None:
            nonlocal last_published
            snapshot = json.dumps(steps, ensure_ascii=False, sort_keys=True)
            if snapshot == last_published:
                return
            last_published = snapshot
            emitted.append((
                ev.PROGRESS,
                {"call_id": parent_call_id, "steps": copy.deepcopy(steps)},
            ))

        publish_steps()
        base_thread = str(
            context.get("planner_thread_id")
            or f"planner_{uuid.uuid4().hex[:16]}"
        )
        rids: list[str] = []
        tasks: list[asyncio.Task] = []
        task_indices: dict[asyncio.Task, int] = {}

        for index, segment in enumerate(segments):
            rid = f"planner_{uuid.uuid4().hex[:12]}"
            rids.append(rid)
            thread_id = f"{base_thread}_{index}"

            async def run_city(
                seg: Any = segment,
                city_rid: str = rid,
                city_thread: str = thread_id,
            ) -> Any:
                with use_model_purpose("planner"):
                    planner = self._deps.new_planner(cfg)
                    return await planner.run(
                        city_request(plan, seg),
                        accumulated_params=city_params(plan, seg),
                        previous_itinerary=None,
                        user_id=context.get("user_id"),
                        session_id=context.get("conversation_id"),
                        request_id=city_rid,
                        travel_state=None,
                        skip_transport=True,
                        thread_id=city_thread,
                    )

            steps[index]["status"] = "active"
            task = asyncio.create_task(run_city())
            tasks.append(task)
            task_indices[task] = index
        publish_steps()

        itineraries: dict[str, Any] = {}
        failures: dict[str, str] = {}
        pending = set(tasks)
        timed_out = False
        try:
            while pending:
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        timed_out = True
                        break
                    timeout: float | None = min(0.05, remaining)
                else:
                    timeout = None
                done, pending = await asyncio.wait(
                    pending,
                    timeout=timeout,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if not done:
                    continue
                for task in done:
                    index = task_indices[task]
                    segment = segments[index]
                    city = segment.city
                    try:
                        result = task.result()
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "[agent] multi-city itinerary %s failed: %s",
                            city, type(exc).__name__,
                        )
                        failures[city] = f"{city}：行程生成失败"
                        steps[index]["status"] = "done"
                        steps[index]["desc"] = f"{city}生成失败"
                        continue
                    param = getattr(result, "param_result", None)
                    if (
                        param is not None
                        and getattr(param, "complete", True) is False
                    ):
                        reply = str(getattr(param, "reply", "") or "").strip()
                        reason = reply or "行程参数不完整"
                        logger.warning(
                            "[agent] multi-city itinerary %s incomplete: %s",
                            city, reason,
                        )
                        failures[city] = f"{city}：{reason}"
                        steps[index]["status"] = "done"
                        steps[index]["desc"] = f"{city}生成失败"
                        continue
                    itinerary = getattr(result, "itinerary", None)
                    if (
                        itinerary is None
                        or getattr(itinerary, "status", None) == "error"
                    ):
                        result_errors = getattr(result, "errors", None) or []
                        reason = (
                            str(result_errors[0])
                            if result_errors else "行程生成失败"
                        )
                        logger.warning(
                            "[agent] multi-city itinerary %s error: %s",
                            city, reason,
                        )
                        failures[city] = f"{city}：{reason}"
                        steps[index]["status"] = "done"
                        steps[index]["desc"] = f"{city}生成失败"
                        continue
                    itineraries[city] = itinerary
                    steps[index]["status"] = "done"
                publish_steps()
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            for rid in rids:
                cleanup_progress(rid)

        if timed_out:
            logger.warning(
                "[agent] multi-city route itinerary exceeded turn deadline",
            )
            return failure(
                ToolStatus.TIMEOUT,
                "多城行程生成超过本轮剩余时间，已取消",
                code="turn_timeout",
                duration_ms=_elapsed_ms(started),
            ), emitted

        merge_errors: list[str] = []
        for segment in segments:
            city = segment.city
            if city in failures:
                merge_errors.append(failures[city])
                continue
            itinerary = itineraries.get(city)
            if itinerary is None:
                merge_errors.append(f"{city}：缺少行程结果")
                continue
            expected = plan.days_per_city[city]
            actual = len(getattr(itinerary, "days", []) or [])
            if actual != expected:
                merge_errors.append(
                    f"{city}：行程天数不符（预期 {expected} 天，实际 {actual} 天）",
                )
        if merge_errors:
            return failure(
                ToolStatus.ERROR,
                "多城行程生成失败：" + "；".join(merge_errors),
                code="route_itinerary_failed",
                duration_ms=_elapsed_ms(started),
            ), emitted

        merged, errors = merge_itineraries(plan, itineraries)
        if merged is None or errors:
            return failure(
                ToolStatus.ERROR,
                "多城行程生成失败：" + "；".join(errors or ["行程生成失败"]),
                code="route_itinerary_failed",
                duration_ms=_elapsed_ms(started),
            ), emitted

        enriched_merged = enrich_itinerary_guides(merged)
        artifact_id = new_artifact_id()
        provenance: dict[str, Any] = {
            "plugin": "trip_planner",
            "tool": "attraction_plan" if draft_only else "route_plan",
            "demo": False,
            "fallback": False,
        }
        if draft_only:
            provenance.update({
                "stage": "attraction",
                "stays": [dataclasses.asdict(stay) for stay in hotel_stays(plan)],
                "anchors": itinerary_anchor_keywords(enriched_merged),
                "return_to_origin": bool(plan.return_to_origin),
            })
            route_artifact_id = context.get("route_choice_artifact_id")
            if isinstance(route_artifact_id, str) and route_artifact_id:
                provenance["route_artifact_id"] = route_artifact_id
            route_index = context.get("route_choice_route_index")
            if isinstance(route_index, int) and not isinstance(route_index, bool):
                provenance["route_index"] = route_index
        artifact = Artifact(
            id=artifact_id,
            renderer="itinerary",
            title=enriched_merged.title,
            data=enriched_merged.model_dump(),
            provenance=provenance,
        )
        emitted.append((
            ev.ARTIFACT,
            {
                **artifact.to_event(),
                "call_id": parent_call_id,
                "parent_call_id": parent_call_id,
            },
        ))
        if draft_only:
            status = "PARTIAL" if merged.status == "partial" else "OK"
            report = SubAgentReport(
                status=status,
                summary=(
                    f"已生成{plan.total_days}天景点分配"
                    f"（{'→'.join(plan.order)}），等待确认后推荐酒店"
                ),
                artifacts=[artifact_id],
            )
            out = self._deps.delegate_outcome(report)
            out.duration_ms = _elapsed_ms(started)
            out.artifact = artifact
            out.extra["artifact_already_emitted"] = True
            out.content = f"{out.content}\n\n{_itinerary_digest(enriched_merged)}"
            self._deps.call_state.route_itinerary_cities = list(plan.order)
            return out, emitted

        hotel_artifact, hotel_events, hotel_digest = (
            await self._run_itinerary_hotel_stage(
                plan,
                enriched_merged,
                context,
                cfg=cfg,
                parent_call_id=parent_call_id,
                deadline=deadline,
            )
        )
        emitted.extend(hotel_events)
        report_artifacts = [artifact_id]
        if hotel_artifact is not None:
            hotel_call_id = f"{parent_call_id}:hotels"
            if len(hotel_call_id) > 128:
                hotel_call_id = (
                    f"{parent_call_id[:110]}:{uuid.uuid4().hex[:8]}"
                )
            emitted.append((
                ev.ARTIFACT,
                {
                    **hotel_artifact.to_event(),
                    "call_id": hotel_call_id,
                    "parent_call_id": parent_call_id,
                },
            ))
            report_artifacts.append(hotel_artifact.id)
        status = "PARTIAL" if merged.status == "partial" else "OK"
        summary = (
            f"已生成{plan.total_days}天多城行程"
            f"（{'→'.join(plan.order)}）"
        )
        if hotel_artifact is not None:
            summary += "；已按行程景点推荐酒店"
        report = SubAgentReport(
            status=status,
            summary=summary,
            artifacts=report_artifacts,
        )
        out = self._deps.delegate_outcome(report)
        out.duration_ms = _elapsed_ms(started)
        out.artifact = artifact
        out.extra["artifact_already_emitted"] = True
        out.content = f"{out.content}\n\n{_itinerary_digest(merged)}"
        if hotel_digest:
            out.content += f"\n\n{hotel_digest}"
        self._deps.call_state.route_itinerary_cities = list(plan.order)
        return out, emitted

    async def _run_attraction_planner(
        self,
        spec: DelegateSpec,
        args: dict[str, Any],
        context: dict[str, Any],
        parent_call_id: str,
        *,
        deadline: float | None = None,
    ) -> tuple[ToolOutcome, list[ev.AgentEvent]]:
        constraints = args.get(spec.context_name) or {}
        return await self._run_route_itinerary(
            spec,
            args,
            constraints,
            context,
            parent_call_id,
            deadline=deadline,
            draft_only=True,
        )

    async def _run_hotel_planner(
        self,
        spec: DelegateSpec,
        args: dict[str, Any],
        context: dict[str, Any],
        parent_call_id: str,
        *,
        deadline: float | None = None,
    ) -> tuple[ToolOutcome, list[ev.AgentEvent]]:
        started = time.monotonic()
        emitted: list[ev.AgentEvent] = []
        constraints = args.get(spec.context_name) or {}
        if not isinstance(constraints, dict):
            return failure(
                ToolStatus.ERROR,
                "酒店推荐的约束必须是对象",
                code="bad_constraints",
                duration_ms=_elapsed_ms(started),
            ), emitted
        raw_draft = context.get("route_draft")
        try:
            party_draft = RouteDraft.model_validate(
                raw_draft if isinstance(raw_draft, dict) else {},
            )
        except Exception:  # noqa: BLE001 - invalid legacy draft falls back to defaults
            party_draft = RouteDraft()
        party_confirmed = (
            party_draft.party_confirmed
            or constraints.get("party_confirmed") is True
        )
        if not party_confirmed:
            attraction_id = str(
                constraints.get("itinerary_artifact_id") or "",
            ).strip() or None
            pending = RouteDraft.model_validate({
                **party_draft.model_dump(mode="json"),
                "travelers": 1,
                "room_type": "大床房",
                "pending": "party",
                "pending_attraction_artifact_id": attraction_id,
                "pending_hotel_constraints": copy.deepcopy(constraints),
                "answer_error": None,
            })
            await self._save_route_draft(context, pending)
            question = "确认同行人数和房型"
            report = SubAgentReport(
                status="NEED_INPUT",
                summary=question,
                need_input={
                    "question": question,
                    "options": [],
                    "field": "route_party",
                    "input_type": "party",
                    "travelers": 1,
                    "room_type": "大床房",
                    "max_travelers": 9,
                    "room_types": list(ev.ROOM_TYPE_OPTIONS),
                },
            )
            out = self._deps.delegate_outcome(report)
            out.duration_ms = _elapsed_ms(started)
            out.extra["route_draft"] = pending.model_dump(mode="json")
            return out, emitted
        stays: list[HotelStay] = []
        raw_stays = constraints.get("stays")
        if isinstance(raw_stays, list):
            for row in raw_stays:
                if not isinstance(row, dict):
                    continue
                city = str(row.get("city") or "").strip()
                checkin = str(row.get("checkin") or "").strip()
                checkout = str(row.get("checkout") or "").strip()
                nights = row.get("nights")
                if not city or not checkin or not checkout or type(nights) is not int or nights <= 0:
                    continue
                stays.append(HotelStay(city=city, checkin=checkin, checkout=checkout, nights=nights))
        if not stays:
            return failure(
                ToolStatus.ERROR,
                "景点分配缺少可推荐酒店的住宿日期",
                code="bad_constraints",
                duration_ms=_elapsed_ms(started),
            ), emitted
        anchors_raw = constraints.get("anchors")
        anchors = (
            {str(city): str(keyword) for city, keyword in anchors_raw.items() if str(keyword).strip()}
            if isinstance(anchors_raw, dict) else {}
        )
        itinerary_artifact_id = str(constraints.get("itinerary_artifact_id") or "").strip()
        route_artifact_id = str(constraints.get("route_artifact_id") or "").strip() or None
        cfg = self._deps.load_config("trip_planner")
        hotel_artifact, stage_events, digest = await self._run_itinerary_hotel_stage(
            None,
            None,
            context,
            cfg=cfg,
            parent_call_id=parent_call_id,
            deadline=deadline,
            stays=stays,
            anchors=anchors,
            itinerary_artifact_id=itinerary_artifact_id or None,
            route_artifact_id=route_artifact_id,
        )
        emitted.extend(stage_events)
        if hotel_artifact is None:
            message = digest.strip() or "没有可用的酒店查询来源"
            return failure(
                ToolStatus.ERROR,
                message,
                code="hotel_recommend_failed",
                duration_ms=_elapsed_ms(started),
            ), emitted
        emitted.append((
            ev.ARTIFACT,
            {
                **hotel_artifact.to_event(),
                "call_id": parent_call_id,
                "parent_call_id": parent_call_id,
            },
        ))
        records = hotel_artifact.data.get("stays") if isinstance(hotel_artifact.data, dict) else []
        ok_count = sum(
            1 for record in (records or [])
            if isinstance(record, dict) and record.get("status") == "ok"
        )
        status = "OK" if ok_count == len(stays) else "PARTIAL"
        report = SubAgentReport(
            status=status,
            summary=(
                f"已按景点为{len(stays)}个城市推荐酒店候选"
                f"（{ok_count} 个城市有结果），等待用户选择"
            ),
            artifacts=[hotel_artifact.id],
        )
        out = self._deps.delegate_outcome(report)
        out.duration_ms = _elapsed_ms(started)
        out.artifact = hotel_artifact
        out.extra["artifact_already_emitted"] = True
        out.content = f"{out.content}\n\n{digest}"
        return out, emitted

    async def _run_final_itinerary_planner(
        self,
        spec: DelegateSpec,
        args: dict[str, Any],
        context: dict[str, Any],
        parent_call_id: str,
        *,
        deadline: float | None = None,
    ) -> tuple[ToolOutcome, list[ev.AgentEvent]]:
        started = time.monotonic()
        final_plan = context.get("final_plan")
        if not isinstance(final_plan, dict):
            return failure(
                ToolStatus.ERROR,
                "最终行程缺少已确认的机票、景点或酒店数据",
                code="missing_final_plan",
                duration_ms=_elapsed_ms(started),
            ), []
        draft = final_plan.get("itinerary")
        selected_hotels = final_plan.get("selected_hotels")
        flights = final_plan.get("flights")
        try:
            final_itinerary, final_hotels, final_flights = compose_final_itinerary(
                draft,
                selected_hotels=selected_hotels if isinstance(selected_hotels, list) else [],
                flights=flights if isinstance(flights, list) else [],
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("[agent] final itinerary compose failed: %s", type(exc).__name__)
            return failure(
                ToolStatus.ERROR,
                "最终行程生成失败",
                code="final_itinerary_failed",
                duration_ms=_elapsed_ms(started),
            ), []
        artifact_id = new_artifact_id()
        provenance: dict[str, Any] = {
            "plugin": "trip_planner",
            "tool": "final_itinerary",
            "demo": False,
            "fallback": False,
            "stage": "final",
        }
        for key in ("itinerary_artifact_id", "hotel_artifact_id", "route_artifact_id"):
            value = final_plan.get(key)
            if isinstance(value, str) and value.strip():
                provenance[key] = value.strip()
        data = {
            **final_itinerary.model_dump(),
            "stage": "final",
            "hotels": final_hotels,
            "flights": final_flights,
            "travelers": final_plan.get("travelers") or 1,
            "room_type": final_plan.get("room_type") or "大床房",
            "party_confirmed": final_plan.get("party_confirmed") is True,
        }
        artifact = Artifact(
            id=artifact_id,
            renderer="itinerary",
            title=final_itinerary.title,
            data=data,
            provenance=provenance,
        )
        emitted: list[ev.AgentEvent] = [
            (
                ev.PROGRESS,
                {
                    "call_id": parent_call_id,
                    "steps": [{
                        "step": 0,
                        "name": "合成最终行程",
                        "desc": "已结合机票、景点和已选酒店",
                        "status": "done",
                    }],
                },
            ),
            (
                ev.ARTIFACT,
                {
                    **artifact.to_event(),
                    "call_id": parent_call_id,
                    "parent_call_id": parent_call_id,
                },
            ),
        ]
        status = "PARTIAL" if str(getattr(final_itinerary, "status", "ok")) == "partial" else "OK"
        report = SubAgentReport(
            status=status,
            summary="已结合已确认的机票、景点和酒店生成最终行程",
            artifacts=[artifact_id],
        )
        out = self._deps.delegate_outcome(report)
        out.duration_ms = _elapsed_ms(started)
        out.artifact = artifact
        out.extra["artifact_already_emitted"] = True
        out.content = f"{out.content}\n\n{_itinerary_digest(final_itinerary)}"
        return out, emitted
