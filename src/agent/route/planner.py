"""Route planner orchestration extracted from AgentRunner."""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import math
import time
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from src.plugin_host.outcome import Artifact, ToolOutcome, ToolStatus, failure
from src.plugin_host.runtime import new_artifact_id

from .. import events as ev
from ..route_intent import parse_request as parse_route_request
from ..route_plan import (
    Question,
    RouteDraft,
    RouteQueryResult,
    apply_leg_overrides,
    build_candidates,
    draft_end_date,
    next_question,
    propose_splits,
    query_plan,
    rank,
    route_digest,
    with_route_feedback,
)
from ..route_split import build_option_sources, suggest_splits
from ..route_tools import (
    flight_args,
    resolve_capabilities,
    tool_plugin,
    train_args,
)
from ..subagents import DelegateSpec, SubAgentReport
from .queries import (
    _ROUTE_LIVE_QUEUE,
    ROUTE_PLUGIN_MIN_INTERVAL_S,
    ROUTE_RATE_LIMIT_MESSAGE,
    ROUTE_RATE_LIMIT_RETRIES,
    _GUIDE_TOOL,
    _RoutePluginBlock,
    _RoutePluginSchedule,
    _RouteQuerySpec,
    _RouteRateLimited,
    _elapsed_ms,
    _route_price,
    _route_today,
    route_rate_limit_message,
)

logger = logging.getLogger("tripflow")


class _RoutePlannerRun:
    """Mutable state and bounded phases for one route-planner invocation."""

    def __init__(
        self,
        workflow: Any,
        spec: DelegateSpec,
        args: dict[str, Any],
        context: dict[str, Any],
        parent_call_id: str,
        deadline: float | None,
    ):
        self.workflow = workflow
        self.spec = spec
        self.args = args
        self.context = context
        self.parent_call_id = parent_call_id
        self.deadline = deadline
        self.started = time.monotonic()
        self.cfg = workflow._deps.load_config("route_planner")
        self.emitted: list[ev.AgentEvent] = []
        self.live_queue = context.get("_route_live_queue")
        if self.live_queue is None:
            self.live_queue = _ROUTE_LIVE_QUEUE.get()
        self.streaming = isinstance(self.live_queue, asyncio.Queue)
        self.today = _route_today(context)
        self.answer_feedback = str(
            context.pop("route_answer_feedback", "") or "",
        ).strip()
        self.steps: list[dict[str, Any]] = [
            {"step": 0, "name": "确认行程", "desc": "正在确认行程", "status": "active"},
            {"step": 1, "name": "查询机票", "desc": "等待查询", "status": "pending"},
            {"step": 2, "name": "汇总排序", "desc": "等待汇总", "status": "pending"},
        ]
        self.last_published: str | None = None
        self.outcome: tuple[ToolOutcome, list[ev.AgentEvent]] | None = None
        self.draft: RouteDraft | None = None
        self.candidates: list[Any] = []
        self.query_candidates: list[Any] = []
        self.plan: Any = None
        self.refresh_keys: set[tuple[Any, ...]] = set()
        self.capabilities: Any = None
        self.flight_source = ""
        self.specs: list[_RouteQuerySpec] = []
        self.train_specs: list[_RouteQuerySpec] = []
        self.results: dict[Any, Any] = {}
        self.totals = {"flight": 0}
        self.completed = {"flight": 0}
        self.failed = {"flight": 0}
        self.rate_limited_queries = False
        self.rate_limited_sources: set[str] = set()
        self.limited_sources_seen: set[str] = set()
        self.request_payload: dict[str, Any] = {}
        self.pending_markers: set[tuple[str, ...]] = set()
        self.artifact: Artifact | None = None
        self.last_stream_snapshot = 0.0
        self.semaphore: asyncio.Semaphore | None = None
        self.plugin_blocks: dict[str, _RoutePluginBlock] = {}
        self.plugin_schedules: dict[str, _RoutePluginSchedule] = {}
        self.cutoff = 0.0
        self.processed: set[tuple[str, tuple[str, ...]]] = set()
        self.ranked: list[Any] = []
        self.missing_legs: dict[Any, Any] = {}
        self.auth_failed = False
        self.question: Question | None = None

    def emit_event(self, event: str, data: dict[str, Any]) -> None:
        if self.streaming:
            self.live_queue.put_nowait(("live", event, data))
        else:
            self.emitted.append((event, data))

    def publish_steps(self) -> None:
        snapshot = json.dumps(self.steps, ensure_ascii=False, sort_keys=True)
        if snapshot == self.last_published:
            return
        self.last_published = snapshot
        self.emit_event(
            ev.PROGRESS,
            {"call_id": self.parent_call_id, "steps": copy.deepcopy(self.steps)},
        )

    def refresh_query_steps(self) -> None:
        total = self.totals["flight"]
        if total == 0:
            self.steps[1]["status"] = "done"
            self.steps[1]["desc"] = "无需查询"
        elif self.completed["flight"] < total:
            self.steps[1]["status"] = "active"
            self.steps[1]["desc"] = f"已查 {self.completed['flight']}/{total}"
        else:
            self.steps[1]["status"] = "done"
            desc = f"已查 {self.completed['flight']}/{total}"
            if self.failed["flight"]:
                desc += f"，失败 {self.failed['flight']}"
            self.steps[1]["desc"] = desc
        if self.steps[2]["status"] == "pending":
            self.steps[2]["desc"] = "等待所有查询返回"

    @staticmethod
    def marker_for(spec_item: _RouteQuerySpec) -> tuple[str, ...] | None:
        if spec_item.kind == "flight":
            return ("flight", *spec_item.key)
        if spec_item.kind == "train":
            return tuple(spec_item.key)
        return None

    def route_notes_for(self, *, auth_failed: bool = False) -> list[str]:
        notes = [
            "交通价格为参考价，实时变动，以预订链接页为准。",
            "确认路线后先生成景点分配，再按景点位置推荐住宿并生成最终行程。",
        ]
        if auth_failed:
            notes.append("天翼出行鉴权失败，请更新天翼出行的 Key 后重试。")
        if self.rate_limited_queries:
            notes.extend(f"{message}。" for message in self.rate_limit_messages())
        return notes

    def rate_limit_messages(self) -> list[str]:
        sources = sorted(self.limited_sources_seen) or [""]
        return list(dict.fromkeys(
            route_rate_limit_message(source) for source in sources
        ))

    def route_provenance(self) -> dict[str, Any]:
        all_specs = [*self.specs, *self.train_specs]
        sources = list(dict.fromkeys(item.source for item in all_specs))
        demo = any(item.demo for item in all_specs) or any(
            bool(getattr(item, "demo", False))
            for item in self.results.values()
        )
        return {
            "plugin": "route_planner",
            "tool": "compare_routes",
            "demo": demo,
            "fallback": False,
            "sources": sources,
        }

    def build_route_data(
        self,
        ranked: list[Any],
        *,
        auth_failed: bool = False,
    ) -> dict[str, Any]:
        routes = [
            item.model_dump(exclude={
                "dropped", "travelers", "rooms", "room_type",
                "return_to_origin", "stays", "hotel_cny",
            })
            for item in ranked
        ]
        failed = sum(
            1 for item in self.results.values()
            if item is None
            or (
                item.get("status")
                if isinstance(item, dict)
                else getattr(item, "status", "")
            ) != "ok"
        )
        return {
            "request": self.request_payload,
            "routes": routes,
            "stats": {
                "flight_queries": len(self.plan.flights),
                "train_queries": len(self.train_specs),
                "failed": failed,
                "dropped_routes": len(self.candidates) - len(ranked),
                "elapsed_ms": _elapsed_ms(self.started),
            },
            "generated_at": datetime.now(
                ZoneInfo("Asia/Shanghai"),
            ).isoformat(timespec="seconds"),
            "notes": self.route_notes_for(auth_failed=auth_failed),
        }

    def emit_stream_snapshot(self, *, force: bool = False) -> None:
        if not self.streaming or self.artifact is None:
            return
        now = time.monotonic()
        if (
            not force
            and self.last_stream_snapshot
            and now - self.last_stream_snapshot < 0.35
        ):
            return
        self.last_stream_snapshot = now
        partial_ranked = rank(
            self.candidates, self.results, pending=self.pending_markers,
        )
        self.artifact.data = self.build_route_data(partial_ranked)
        self.artifact.provenance = self.route_provenance()
        self.emit_event(ev.ARTIFACT, {
            **self.artifact.to_event(),
            "call_id": self.parent_call_id,
            "parent_call_id": self.parent_call_id,
        })

    def schedule_for(self, source: str) -> _RoutePluginSchedule:
        schedule = self.plugin_schedules.get(source)
        if schedule is None:
            schedule = _RoutePluginSchedule(
                max_parallel=max(1, int(self.cfg.route_plugin_parallel)),
                min_interval_s=ROUTE_PLUGIN_MIN_INTERVAL_S,
            )
            self.plugin_schedules[source] = schedule
        return schedule

    async def guarded(
        self,
        spec_item: _RouteQuerySpec,
    ) -> tuple[_RouteQuerySpec, Any]:
        schedule = self.schedule_for(spec_item.source)
        owns_recovery = False
        for attempt in range(ROUTE_RATE_LIMIT_RETRIES + 1):
            await schedule.wait_for_pause()
            async with self.semaphore, schedule.semaphore:
                block = self.plugin_blocks.get(spec_item.source)
                if block is not None:
                    return spec_item, self.workflow._blocked_route_result(spec_item, block)
                if (
                    not owns_recovery
                    and spec_item.source in self.rate_limited_sources
                ):
                    self.rate_limited_queries = True
                    return spec_item, self.workflow._rate_limited_route_result(
                        spec_item,
                        route_rate_limit_message(spec_item.source),
                    )
                await schedule.prepare_start()
                try:
                    result = await self.workflow._perform_route_query(
                        spec_item, self.context, self.plugin_blocks,
                    )
                except _RouteRateLimited as limited:
                    self.limited_sources_seen.add(spec_item.source)
                    schedule.pause(limited.retry_after_s)
                    if (
                        attempt < ROUTE_RATE_LIMIT_RETRIES
                        and (
                            owns_recovery
                            or spec_item.source not in self.rate_limited_sources
                        )
                    ):
                        owns_recovery = True
                        self.rate_limited_sources.add(spec_item.source)
                        continue
                    self.rate_limited_sources.add(spec_item.source)
                    self.rate_limited_queries = True
                    return spec_item, self.workflow._rate_limited_route_result(
                        spec_item, limited.message,
                    )
                if owns_recovery:
                    self.rate_limited_sources.discard(spec_item.source)
                return spec_item, result
        raise AssertionError("unreachable route retry state")

    def accept_result(self, spec_item: _RouteQuerySpec, result: Any) -> None:
        marker = (spec_item.kind, spec_item.key)
        if marker in self.processed:
            return
        self.processed.add(marker)
        pending_marker = self.marker_for(spec_item)
        if pending_marker is not None:
            self.pending_markers.discard(pending_marker)
        self.completed.setdefault(spec_item.kind, 0)
        self.failed.setdefault(spec_item.kind, 0)
        self.completed[spec_item.kind] += 1
        status = (
            result.get("status")
            if isinstance(result, dict)
            else getattr(result, "status", "error")
        )
        if status != "ok":
            self.failed[spec_item.kind] += 1
        self.results[spec_item.key] = result

    async def run_query_wave(
        self,
        specs: list[_RouteQuerySpec],
        *,
        refresh_progress: bool,
    ) -> None:
        task_specs = {
            asyncio.create_task(self.guarded(spec_item)): spec_item
            for spec_item in specs
        }
        active = set(task_specs)
        try:
            while active:
                remaining = self.cutoff - time.monotonic()
                if remaining <= 0:
                    break
                done, active = await asyncio.wait(
                    active,
                    timeout=remaining,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if not done:
                    break
                for task in done:
                    spec_item = task_specs[task]
                    try:
                        _, result = task.result()
                    except asyncio.CancelledError:
                        continue
                    except Exception as exc:  # noqa: BLE001
                        logger.warning(
                            "[route] %s query worker failed: %s",
                            "flight" if refresh_progress else "train",
                            type(exc).__name__,
                        )
                        result = RouteQueryResult(
                            status="error",
                            source=spec_item.source,
                            demo=spec_item.demo,
                            message="查询异常",
                        )
                    self.accept_result(spec_item, result)
                    if refresh_progress:
                        self.refresh_query_steps()
                        self.publish_steps()
                if self.streaming and done:
                    self.emit_stream_snapshot()
        except asyncio.CancelledError:
            for task in task_specs:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*task_specs, return_exceptions=True)
            raise
        if active:
            for task in active:
                task.cancel()
            await asyncio.gather(*active, return_exceptions=True)
            for task, spec_item in task_specs.items():
                if (spec_item.kind, spec_item.key) in self.processed:
                    continue
                self.accept_result(spec_item, RouteQueryResult(
                    status="timeout",
                    source=spec_item.source,
                    demo=spec_item.demo,
                    message="查询超时",
                ))


class RoutePlannerMixin:
    """Price-comparison planner, split questions, and result assembly."""

    _deps: Any

    async def _run_route_planner(
        self,
        spec: DelegateSpec,
        args: dict[str, Any],
        context: dict[str, Any],
        parent_call_id: str,
        *,
        deadline: float | None = None,
    ) -> tuple[ToolOutcome, list[ev.AgentEvent]]:
        run = _RoutePlannerRun(
            self, spec, args, context, parent_call_id, deadline,
        )
        if not await self._route_prepare_draft(run):
            return run.outcome
        if not await self._route_prepare_queries(run):
            return run.outcome
        await run.run_query_wave(run.specs, refresh_progress=True)
        await self._route_prepare_train_wave(run)
        return await self._route_finish_plan(run)

    async def _route_prepare_draft(self, run: _RoutePlannerRun) -> bool:
        run.publish_steps()
        supplied = run.args.get(run.spec.context_name)
        if supplied is None:
            supplied = {}
        if not isinstance(supplied, dict):
            run.outcome = (
                failure(
                    ToolStatus.ERROR,
                    "路线比较的 constraints 必须是对象",
                    code="bad_arguments",
                    duration_ms=_elapsed_ms(run.started),
                ),
                run.emitted,
            )
            return False

        raw: dict[str, Any] = {}
        parsed = parse_route_request(
            str(run.context.get("user_text") or ""), run.today,
        )
        if isinstance(parsed, dict):
            raw.update({
                key: value for key, value in parsed.items() if value is not None
            })
        raw.update({
            key: value
            for key, value in supplied.items()
            if key in RouteDraft.model_fields and value is not None
        })
        inherited = run.context.get("route_draft")
        if isinstance(inherited, dict):
            def identity(value: dict[str, Any]):
                origin = value.get("origin")
                origin = (
                    origin.strip().removesuffix("市").strip()
                    if isinstance(origin, str)
                    else None
                )
                destinations = value.get("destinations")
                cities = frozenset(
                    city.strip().removesuffix("市").strip()
                    for city in destinations
                    if isinstance(city, str) and city.strip()
                ) if isinstance(destinations, list) else frozenset()
                return origin, cities

            if identity(raw)[0] and identity(raw)[1] and identity(raw) == identity(inherited):
                for key in (
                    "origin", "destinations", "days_total", "start_date", "end_date",
                    "preferences", "days_per_city", "order", "return_to_origin",
                    "travelers", "room_type", "party_confirmed",
                    "leg_overrides", "pending", "pending_leg", "pending_legs",
                    "pending_hotel_keys", "asked_legs", "many_legs_asked",
                    "pending_attraction_artifact_id", "pending_hotel_constraints",
                    "hotel_question_asked", "suppress_missing_questions",
                    "date_error", "destination_error",
                ):
                    if raw.get(key) is None and inherited.get(key) is not None:
                        raw[key] = copy.deepcopy(inherited[key])

        validation_error: ValidationError | None = None
        try:
            run.draft = RouteDraft.model_validate(raw)
        except ValidationError as first_error:
            cleaned = copy.deepcopy(raw)
            for error in first_error.errors():
                loc = error.get("loc") or ()
                field = (
                    str(loc[0]) if loc and loc[0] != "__root__" else "days_per_city"
                )
                cleaned.pop(field, None)
            try:
                run.draft = RouteDraft.model_validate(cleaned)
            except ValidationError as second_error:
                validation_error = second_error
        if run.draft is None:
            run.steps[0]["desc"] = "行程约束不合法"
            run.steps[0]["status"] = "done"
            run.publish_steps()
            logger.info(
                "[route] invalid constraints after validation retry: %s",
                type(validation_error).__name__,
            )
            run.outcome = (
                failure(
                    ToolStatus.ERROR,
                    "路线比较约束不合法，请检查出发地、目的地、日期和天数分配",
                    code="bad_arguments",
                    duration_ms=_elapsed_ms(run.started),
                ),
                run.emitted,
            )
            return False

        if not run.draft.party_confirmed:
            run.draft = RouteDraft.model_validate({
                **run.draft.model_dump(mode="json"),
                "travelers": 1,
                "room_type": "大床房",
            })
        question = next_question(run.draft, run.today)
        if question is not None and question.kind == "days_per_city":
            question = await self._route_split_question(run.draft, question, run.context)
        if question is None:
            run.draft.pending = None
            run.draft.pending_leg = None
            run.draft.pending_legs = []
            run.draft.pending_hotel_keys = []
            return True

        run.draft.pending = question.kind
        run.draft.pending_leg = None
        run.draft.pending_legs = []
        run.draft.pending_hotel_keys = []
        run.steps[0]["desc"] = "需要补充行程信息"
        run.steps[0]["status"] = "done"
        run.publish_steps()
        need_input = {
            "question": question.question,
            "options": question.options,
            "field": f"route_{question.kind}",
            "input_type": question.input_type,
        }
        if question.option_sources:
            need_input["option_sources"] = question.option_sources
        if question.input_type in {"date", "date_range"}:
            need_input.update({"min": question.min, "max": question.max})
        elif question.input_type == "party":
            need_input.update({
                "travelers": run.draft.travelers,
                "room_type": run.draft.room_type,
                "max_travelers": 9,
                "room_types": list(ev.ROOM_TYPE_OPTIONS),
            })
        report = SubAgentReport(
            status="NEED_INPUT",
            summary=question.question,
            need_input=need_input,
        )
        out = self._deps.delegate_outcome(report)
        out.duration_ms = _elapsed_ms(run.started)
        out.extra["route_draft"] = run.draft.model_dump(mode="json")
        if run.answer_feedback:
            out.extra["answer_feedback"] = run.answer_feedback
        await self._save_route_draft(run.context, run.draft)
        run.outcome = (out, run.emitted)
        return False

    async def _route_prepare_queries(self, run: _RoutePlannerRun) -> bool:
        draft = run.draft
        run.candidates = apply_leg_overrides(
            build_candidates(draft), draft.leg_overrides,
        )
        if not run.candidates:
            run.steps[0]["desc"] = "无法生成候选路线"
            run.steps[0]["status"] = "done"
            run.publish_steps()
            run.outcome = (
                failure(
                    ToolStatus.ERROR,
                    "无法生成候选路线，请检查出发地、目的地和游玩顺序",
                    code="no_routes",
                    duration_ms=_elapsed_ms(run.started),
                ),
                run.emitted,
            )
            return False
        run.query_candidates = [
            candidate for candidate in run.candidates if not candidate.dropped
        ]
        run.plan = query_plan(run.query_candidates)
        run.refresh_keys = {
            tuple(item)
            for item in run.context.get("route_refresh_keys", [])
            if isinstance(item, (list, tuple))
        }
        entries = await self._deps.mount_entries(
            "transport", run.context.get("user_id"),
        )
        run.capabilities = resolve_capabilities(entries)
        if run.capabilities is None:
            run.steps[0]["desc"] = "没有可用的机票查询插件"
            run.steps[0]["status"] = "done"
            run.publish_steps()
            run.outcome = (
                failure(
                    ToolStatus.ERROR,
                    "没有可用的机票查询插件",
                    code="no_flight_tool",
                    duration_ms=_elapsed_ms(run.started),
                ),
                run.emitted,
            )
            return False

        run.steps[0]["desc"] = (
            f"已确认 {len(run.candidates)} 条候选路线、"
            f"{draft.days_total - (1 if draft.return_to_origin else 0)} 晚"
        )
        run.steps[0]["status"] = "done"
        run.flight_source = tool_plugin(run.capabilities.flight)
        for origin, dest, travel_date in run.plan.flights:
            leg_key = f"{origin}-{dest}-{travel_date}"
            override = (draft.leg_overrides or {}).get(leg_key)
            if (
                isinstance(override, dict)
                and override.get("mode") in {"train", "user"}
            ):
                continue
            run.specs.append(_RouteQuerySpec(
                kind="flight",
                key=(origin, dest, travel_date),
                tool=run.capabilities.flight,
                args=flight_args(
                    run.capabilities.flight,
                    {"origin": origin, "dest": dest, "date": travel_date},
                ),
                source=run.flight_source,
                demo=run.flight_source == "flight-hotel-mock",
                mount="transport",
                refresh=("flight", origin, dest, travel_date) in run.refresh_keys,
            ))
        run.totals = {"flight": sum(item.kind == "flight" for item in run.specs)}
        run.refresh_query_steps()
        run.publish_steps()
        run.pending_markers = {
            marker
            for marker in (run.marker_for(item) for item in run.specs)
            if marker is not None
        }
        start = draft.start_date
        assert start is not None
        total_days = int(draft.days_total or 0)
        run.request_payload = {
            "origin": draft.origin,
            "destinations": list(draft.destinations or []),
            "days_total": total_days,
            "start_date": start.isoformat(),
            "end_date": draft_end_date(
                start, total_days, draft.return_to_origin,
            ).isoformat(),
            "preferences": draft.preferences,
            "nights": total_days - (1 if draft.return_to_origin else 0),
            "days_per_city": dict(zip(
                draft.destinations or [],
                draft.days_per_city or [],
                strict=True,
            )),
            "return_to_origin": draft.return_to_origin,
            "travelers": draft.travelers,
            "rooms": math.ceil(draft.travelers / 2),
            "room_type": draft.room_type,
            "party_confirmed": draft.party_confirmed,
        }
        run.artifact = Artifact(
            id=new_artifact_id(),
            renderer="route-compare",
            title="多城市路线参考价",
            data={},
            provenance=run.route_provenance(),
        )
        if run.streaming:
            run.emit_stream_snapshot(force=True)
        run.semaphore = asyncio.Semaphore(
            min(4, max(1, int(run.cfg.max_parallel_tool_calls))),
        )
        run.cutoff = run.started + float(run.cfg.turn_deadline_s)
        if run.deadline is not None:
            run.cutoff = min(run.cutoff, float(run.deadline))
        return True

    async def _route_prepare_train_wave(self, run: _RoutePlannerRun) -> None:
        if not run.capabilities.train:
            return
        draft = run.draft
        for origin, dest, travel_date in run.plan.flights:
            key = (origin, dest, travel_date)
            flight_result = run.results.get(key)
            status = (
                flight_result.get("status")
                if isinstance(flight_result, dict)
                else getattr(flight_result, "status", "empty")
            )
            override = (draft.leg_overrides or {}).get("-".join(key))
            mode = override.get("mode") if isinstance(override, dict) else None
            if mode == "user":
                continue
            if status == "ok" and mode != "train":
                continue
            source = tool_plugin(run.capabilities.train)
            run.train_specs.append(_RouteQuerySpec(
                kind="train",
                key=("train", origin, dest, travel_date),
                tool=run.capabilities.train,
                args=train_args(
                    run.capabilities.train,
                    {"origin": origin, "dest": dest, "date": travel_date},
                ),
                source=source,
                demo=source == "flight-hotel-mock",
                mount="transport",
                refresh=("train", origin, dest, travel_date) in run.refresh_keys,
            ))
        if not run.train_specs:
            return
        run.pending_markers.update({
            marker
            for marker in (run.marker_for(item) for item in run.train_specs)
            if marker is not None
        })
        run.emit_stream_snapshot(force=True)
        await run.run_query_wave(run.train_specs, refresh_progress=False)

    @staticmethod
    def _route_train_description(run: _RoutePlannerRun, leg: Any) -> str:
        if not run.capabilities.train:
            return ""
        result = run.results.get(("train", leg.origin, leg.dest, leg.date))
        status = (
            result.get("status")
            if isinstance(result, dict)
            else getattr(result, "status", "empty")
        )
        price = _route_price(
            result.get("price_cny")
            if isinstance(result, dict)
            else getattr(result, "price_cny", None)
        )
        if status != "ok" or price is None:
            return "改用火车｜暂未查到火车"
        duration = (
            result.get("duration_min")
            if isinstance(result, dict)
            else getattr(result, "duration_min", None)
        )
        detail = f"¥{int(price) if float(price).is_integer() else price}"
        if isinstance(duration, (int, float)) and duration > 0:
            minutes = int(duration)
            hours, rest = divmod(minutes, 60)
            if hours and rest:
                detail += f" · {hours} 小时 {rest} 分钟"
            elif hours:
                detail += f" · {hours} 小时"
            else:
                detail += f" · {rest} 分钟"
        return f"改用火车｜{detail}"

    def _route_missing_leg_question(
        self,
        run: _RoutePlannerRun,
    ) -> Question | None:
        draft = run.draft
        if run.auth_failed or draft.suppress_missing_questions:
            return None
        keys = list(run.missing_legs)
        reason_labels = {
            "timeout": "查询超时",
            "error": "查询失败",
            "empty": "没查到",
            "rate_limited": "上游限流（请求过于频繁）",
            "auth": "需要先连接授权",
            "unavailable": "查询来源暂不可用",
            "pending": "仍在查询",
            "skipped": "无需查询",
        }
        if len(keys) > 3:
            if draft.many_legs_asked:
                return None
            draft.many_legs_asked = True
            draft.pending = "leg"
            draft.pending_leg = None
            draft.pending_legs = keys
            reasons = list(dict.fromkeys(
                reason_labels.get(
                    run.missing_legs[key].status,
                    "查询暂未完成",
                )
                for key in keys))
            options = []
            if run.capabilities.train:
                options.append("全部改用火车｜逐段查火车")
            options.extend([
                "稍后重试｜只重查缺失的航段",
                "先看已有结果｜不再询问",
            ])
            return with_route_feedback(Question(
                kind="leg",
                question=(
                    f"有 {len(keys)} 个航段暂未取得可用交通结果"
                    f"（原因：{'、'.join(reasons)}），要怎么处理？"
                ),
                options=options,
            ), draft)
        if not keys or draft.many_legs_asked or len(draft.asked_legs) >= 3:
            return None
        key = next((item for item in keys if item not in draft.asked_legs), None)
        if key is None:
            return None
        leg = run.missing_legs[key]
        affected = sum(
            1 for route in run.ranked
            if any(item.key == key and item.status != "ok" for item in route.legs)
        )
        try:
            parsed = date.fromisoformat(leg.date)
            date_label = f"{parsed.month}月{parsed.day}日"
        except ValueError:
            date_label = leg.date
        if leg.status == "empty":
            prompt = f"{date_label} {leg.origin}→{leg.dest} 没查到航班。"
            prompt += (
                "要改用火车、放弃，还是直接输入这一段的价格？"
                if run.capabilities.train
                else "要放弃，还是直接输入这一段的价格？"
            )
        elif leg.status == "rate_limited":
            prompt = (
                f"{date_label} {leg.origin}→{leg.dest} 请求过于频繁"
                "（上游限流）。"
            )
            prompt += (
                "要稍后重试、改用火车、放弃，还是直接输入这一段的价格？"
                if run.capabilities.train
                else "要稍后重试、放弃，还是直接输入这一段的价格？"
            )
        else:
            prompt = (
                f"{date_label} {leg.origin}→{leg.dest} "
                f"{reason_labels.get(leg.status, '查询暂未完成')}。"
            )
            prompt += (
                "要稍后重试、改用火车、放弃，还是直接输入这一段的价格？"
                if run.capabilities.train
                else "要稍后重试、放弃，还是直接输入这一段的价格？"
            )
        options = []
        if leg.status != "empty":
            options.append("稍后重试｜只重查这一段")
        if run.capabilities.train:
            options.append(self._route_train_description(run, leg))
        options.append(f"放弃含这一段的路线｜共有 {affected} 条")
        draft.asked_legs.append(key)
        draft.pending = "leg"
        draft.pending_leg = key
        draft.pending_legs = [key]
        return with_route_feedback(
            Question(kind="leg", question=prompt, options=options), draft,
        )

    async def _route_finish_plan(
        self,
        run: _RoutePlannerRun,
    ) -> tuple[ToolOutcome, list[ev.AgentEvent]]:
        run.refresh_query_steps()
        run.steps[2]["desc"] = "正在汇总参考价并排序"
        run.steps[2]["status"] = "active"
        run.publish_steps()
        run.ranked = rank(run.candidates, run.results)
        if run.ranked:
            run.steps[2]["desc"] = (
                f"已汇总 {len(run.ranked)} 条路线，交通参考价已生成"
            )
        else:
            run.steps[2]["desc"] = "没有可展示的路线"
        run.steps[2]["status"] = "done"
        run.publish_steps()

        for route in run.ranked:
            for leg in route.legs:
                if leg.status != "ok":
                    run.missing_legs.setdefault(leg.key, leg)
        run.auth_failed = any(
            item.status == "auth" for item in run.missing_legs.values()
        ) or any(
            (
                item.get("status")
                if isinstance(item, dict)
                else getattr(item, "status", None)
            ) == "auth"
            for item in run.results.values()
        )
        run.question = self._route_missing_leg_question(run)
        if run.question is None:
            run.draft.pending = None
            run.draft.pending_leg = None
            run.draft.pending_legs = []
            run.draft.pending_hotel_keys = []

        run.artifact.data = run.build_route_data(
            run.ranked, auth_failed=run.auth_failed,
        )
        run.artifact.provenance = run.route_provenance()
        digest = route_digest(run.draft, run.ranked)
        if run.auth_failed:
            digest += "\n天翼出行鉴权失败，请更新天翼出行的 Key 后重试；本轮不再查询。"
        if run.rate_limited_queries:
            digest += "\n" + "；".join(run.rate_limit_messages()) + "。"
        complete = sum(1 for item in run.ranked if item.complete)
        summary = f"已比较 {len(run.ranked)} 条路线，其中 {complete} 条交通价格完整"
        if run.ranked:
            summary += f"，当前第 1 条为 {'→'.join(run.ranked[0].order)}"
        if run.auth_failed:
            summary += "；鉴权失败，请更新天翼出行的 Key"
        if run.rate_limited_queries:
            summary += "；" + "；".join(run.rate_limit_messages())
        if run.question is not None:
            need_input = {
                "question": run.question.question,
                "options": run.question.options,
                "field": f"route_{run.question.kind}",
                "input_type": run.question.input_type,
            }
            if run.question.input_type in {"date", "date_range"}:
                need_input.update({
                    "min": run.question.min,
                    "max": run.question.max,
                })
            report = SubAgentReport(
                status="NEED_INPUT",
                summary=(
                    f"{run.question.question}；"
                    + "；".join(run.rate_limit_messages())
                    if run.rate_limited_queries
                    else run.question.question
                ),
                artifacts=[run.artifact.id],
                need_input=need_input,
            )
        else:
            report = SubAgentReport(
                status=(
                    "PARTIAL"
                    if any(not item.complete for item in run.ranked)
                    else "OK"
                ),
                summary=summary[:500],
                artifacts=[run.artifact.id],
            )
        out = self._deps.delegate_outcome(report)
        out.duration_ms = _elapsed_ms(run.started)
        out.artifact = run.artifact
        out.content = digest
        out.extra["artifact_already_emitted"] = True
        out.extra["route_draft"] = run.draft.model_dump(mode="json")
        if run.answer_feedback:
            out.extra["answer_feedback"] = run.answer_feedback
        await self._save_route_draft(run.context, run.draft)
        run.emit_event(
            ev.ARTIFACT,
            {
                **run.artifact.to_event(),
                "call_id": run.parent_call_id,
                "parent_call_id": run.parent_call_id,
            },
        )
        return out, run.emitted

    @staticmethod
    def _route_split_option(
        cities: list[str],
        days: list[int],
        reasons: list[str] | None = None,
        *,
        fallback_description: str = "",
        guide_note: str = "",
    ) -> str:
        allocation = " · ".join(
            f"{city} {count} 天"
            for city, count in zip(cities, days, strict=True)
        )
        details: list[str] = []
        if reasons is not None:
            for city, reason in zip(cities, reasons, strict=True):
                reason = reason.strip()
                prefix = f"{city}："
                if reason.startswith(prefix):
                    reason = reason[len(prefix):].strip()
                if reason:
                    details.append(f"{prefix}{reason}")
        description = "；".join(details) or fallback_description.strip() or "按城市数量均分"
        if guide_note:
            suffix = f"；{guide_note}"
            description = description[:160 - len(suffix)] + suffix
        else:
            description = description[:160]
        return f"{allocation}｜{description[:160]}"

    @staticmethod
    def _route_split_fallback_description(
        cities: list[str],
        days: list[int],
    ) -> str:
        count = len(cities)
        total = sum(days)
        if count == 1:
            description = f"只有一个城市，安排 {total} 天"
        else:
            base, remainder = divmod(total, count)
            if remainder == 0:
                description = f"按城市均分，每城 {base} 天"
            elif (
                all(value == base for value in days[:-1])
                and days[-1] == base + remainder
            ):
                description = f"按城市均分，多出的 {remainder} 天给最后一个城市"
            elif (
                days[0] == base + remainder
                and all(value == base for value in days[1:])
            ):
                description = f"按城市均分，多出的 {remainder} 天给第一个城市"
            elif days == [
                base + (1 if index < remainder else 0)
                for index in range(count)
            ]:
                description = f"按城市均分，前 {remainder} 个城市各多 1 天"
            else:
                description = "按城市数量和天数顺序分配"
        return description

    async def _route_split_question(
        self,
        draft: RouteDraft,
        question: Question,
        context: dict[str, Any],
    ) -> Question:
        cities = list(draft.destinations or [])
        guide_rows: list[dict[str, Any]] = []
        research_entries = await self._deps.mount_entries(
            "research", context.get("user_id"),
        )
        guide_tool_available = any(
            str(
                entry.get("name") or ""
                if isinstance(entry, dict)
                else getattr(entry, "name", entry) or ""
            ) == _GUIDE_TOOL
            for entry in research_entries
        )
        if guide_tool_available:
            for city in cities:
                rows: list[dict[str, Any]] = []
                try:
                    outcome = await self._call_route_query(
                        _GUIDE_TOOL,
                        {"city": city},
                        mount="research",
                        context=context,
                    )
                    artifact = outcome.artifact
                    data = (
                        artifact.data
                        if artifact is not None and isinstance(artifact.data, dict)
                        else {}
                    )
                    raw_rows = data.get("guides")
                    if isinstance(raw_rows, list):
                        rows = [
                            dict(row) for row in raw_rows
                            if isinstance(row, dict)
                        ]
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "[route] split guide query failed for %s: %s",
                        city,
                        type(exc).__name__,
                    )
                guide_rows.append({
                    "city": city,
                    "guides": rows,
                    "snapshot_date": str(data.get("snapshot_date") or ""),
                })

        guides_available = any(row.get("guides") for row in guide_rows)
        llm = self._deps.subagent_llms.get("route_planner") or self._deps.llm
        suggestions = await suggest_splits(draft, guide_rows, llm)
        proposals = propose_splits(cities, int(draft.days_total or 0))
        if not suggestions:
            logger.info("[route] split suggestions unavailable; using deterministic plans")

        options: list[str] = []
        option_sources: list[list[dict[str, Any]]] = []
        seen: set[tuple[int, ...]] = set()

        def add_option(
            days: list[int],
            reasons: list[str] | None,
        ) -> None:
            marker = tuple(days)
            if marker in seen or len(options) == 3:
                return
            seen.add(marker)
            options.append(self._route_split_option(
                cities,
                days,
                reasons,
                fallback_description=self._route_split_fallback_description(
                    cities,
                    days,
                ),
                guide_note="" if guides_available else "未参考攻略",
            ))
            option_sources.append(build_option_sources(cities, reasons, guide_rows))

        for suggested_days, reasons in suggestions or []:
            add_option(suggested_days, reasons)
        for split in proposals:
            add_option(split, None)
        update: dict[str, Any] = {"options": options}
        if any(option_sources):
            update["option_sources"] = option_sources
        return question.model_copy(update=update)
