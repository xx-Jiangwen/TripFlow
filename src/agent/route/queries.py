"""Route price-query and resume helpers extracted from AgentRunner."""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import logging
import math
import re
import statistics
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from src.plugin_host.outcome import ToolOutcome, ToolStatus

from ..route_intent import parse_request as parse_route_request
from ..route_plan import (
    RouteDraft,
    RouteQueryResult,
    check_date_answer,
    invalid_date_token_feedback,
    parse_answer as parse_route_answer,
)
from ..route_parsing import parse_route
from ..route_tools import (
    classify,
    flight_args,
    flight_rows,
    hotel_rows,
    resolve_capabilities,
    tianyi_train_rows,
    tool_plugin,
    train_args,
)

logger = logging.getLogger("tripflow")

_DIGEST_DAY_LIMIT = 150
_DIGEST_MAX_ITEMS = 8


_ROUTE_LIVE_QUEUE: ContextVar[asyncio.Queue[tuple[Any, ...]] | None] = ContextVar(
    "route_live_queue", default=None,
)

_GUIDE_TOOL = "guide_search__search_guides"

ROUTE_PLUGIN_MIN_INTERVAL_S = 0.25

ROUTE_RATE_LIMIT_PAUSE_S = 10.0

ROUTE_RATE_LIMIT_MAX_PAUSE_S = 30.0

ROUTE_RATE_LIMIT_RETRIES = 2

ROUTE_RATE_LIMIT_MESSAGE = "请求过于频繁，已暂停查询，请稍后重试"


def route_source_label(source: str) -> str:
    return {
        "tianyi-travel": "天翼出行",
        "flight-hotel-mock": "演示交通",
        "flight_hotel_mock": "演示交通",
        "ctrip-wendao": "携程问道",
        "guide-search": "攻略搜索",
        "poi-search": "景点搜索",
    }.get(str(source or ""), "交通查询来源")


def route_rate_limit_message(source: str) -> str:
    return f"{route_source_label(source)}{ROUTE_RATE_LIMIT_MESSAGE}"

@dataclass(frozen=True)
class _RouteQuerySpec:
    kind: str
    key: tuple[str, ...]
    tool: str
    args: dict[str, Any]
    source: str
    demo: bool
    mount: str
    refresh: bool = False

@dataclass(frozen=True)
class _RoutePluginBlock:
    status: str
    message: str

class _RouteRateLimited(Exception):
    def __init__(
        self,
        retry_after_s: float | None = None,
        message: str | None = None,
    ):
        self.retry_after_s = retry_after_s
        self.message = message or ROUTE_RATE_LIMIT_MESSAGE
        super().__init__("route plugin rate limited")

@dataclass
class _RoutePluginSchedule:
    max_parallel: int
    min_interval_s: float
    semaphore: asyncio.Semaphore = field(init=False)
    pace_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False)
    paused_until: float = field(default=0.0, init=False)
    next_start: float = field(default=0.0, init=False)

    def __post_init__(self) -> None:
        self.semaphore = asyncio.Semaphore(max(1, int(self.max_parallel)))

    async def wait_for_pause(self) -> None:
        while True:
            delay = self.paused_until - time.monotonic()
            if delay <= 0:
                return
            await asyncio.sleep(delay)

    def pause(self, retry_after_s: float | None = None) -> None:
        delay = ROUTE_RATE_LIMIT_PAUSE_S if retry_after_s is None else retry_after_s
        delay = max(0.0, min(ROUTE_RATE_LIMIT_MAX_PAUSE_S, float(delay)))
        self.paused_until = max(
            self.paused_until,
            time.monotonic() + delay,
        )

    async def prepare_start(self) -> None:
        async with self.pace_lock:
            while True:
                now = time.monotonic()
                ready_at = max(self.next_start, self.paused_until)
                if ready_at <= now:
                    break
                await asyncio.sleep(ready_at - now)
            self.next_start = time.monotonic() + max(0.0, self.min_interval_s)

def _route_today(context: dict[str, Any]) -> date:
    value = context.get("today")
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    return datetime.now(ZoneInfo("Asia/Shanghai")).date()

def _route_price(value: Any) -> int | float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number) or number <= 0:
        return None
    return int(number) if number.is_integer() else number

def _route_money(value: float | int) -> float | int:
    return int(value) if float(value).is_integer() else value

def _public_hotel_rows(
    rows: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int | float | None]:
    """Normalize the first six priced hotel rows and their nightly median."""
    priced = [
        (price, row)
        for row in rows
        if isinstance(row, dict)
        and (price := _route_price(row.get("price_cny_per_night"))) is not None
    ][:6]
    if not priced:
        return [], None
    median = statistics.median(price for price, _ in priced)
    public: list[dict[str, Any]] = []
    for _, row in priced:
        item: dict[str, Any] = {
            "name": str(row.get("name") or ""),
            "price_cny_per_night": _route_price(row.get("price_cny_per_night")),
            "area": str(row.get("area") or ""),
            "link": str(row.get("link") or row.get("url") or ""),
        }
        for source_key, target_key in (
            ("rating", "rating"),
            ("star", "star"),
        ):
            if row.get(source_key) is not None:
                item[target_key] = row[source_key]
        image = row.get("image")
        if isinstance(image, str) and image.strip().lower().startswith(
            ("http://", "https://"),
        ):
            item["image"] = image.strip()
        summary = row.get("summary")
        if isinstance(summary, str) and summary.strip():
            item["summary"] = summary.strip()
        tags = row.get("tags")
        if isinstance(tags, list):
            clean_tags = [
                str(tag).strip() for tag in tags if str(tag).strip()
            ][:4]
            if clean_tags:
                item["tags"] = clean_tags
        public.append(item)
    return public, int(median) if float(median).is_integer() else median


class RouteQueriesMixin:
    """Route queries, draft persistence, and resume handling."""

    _deps: Any

    async def _call_route_query(
        self,
        name: str,
        args: dict[str, Any],
        *,
        mount: str,
        context: dict[str, Any],
        refresh: bool = False,
    ) -> ToolOutcome:
        """Call a dependency directly so its intermediate artifacts are not emitted."""
        params = inspect.signature(self._deps.host.call).parameters
        accepts_kwargs = any(
            item.kind is inspect.Parameter.VAR_KEYWORD for item in params.values()
        )
        kwargs: dict[str, Any] = {"mount": mount}
        for key in ("user_id", "conversation_id"):
            if key in params or accepts_kwargs:
                kwargs[key] = context.get(key)
        if "refresh" in params or accepts_kwargs:
            kwargs["refresh"] = bool(refresh)
        return await self._deps.host.call(name, args, **kwargs)

    async def _route_prefetch_call(
        self, context: dict[str, Any],
    ) -> dict[str, str] | None:
        text = context.get("user_text")
        if not isinstance(text, str) or not text.strip():
            return None
        constraints = parse_route_request(text, _route_today(context))
        if constraints is None or not constraints.get("origin"):
            return None
        entries = await self._deps.mount_entries("transport", context.get("user_id"))
        if resolve_capabilities(entries) is None:
            return None
        serializable = {
            key: value.isoformat() if isinstance(value, (date, datetime)) else value
            for key, value in constraints.items()
        }
        return {
            "id": f"host_route_{uuid.uuid4().hex[:12]}",
            "name": "delegate_route_planner",
            "arguments": json.dumps(
                {"request": text, "constraints": serializable},
                ensure_ascii=False,
            ),
        }

    @staticmethod
    def _merge_route_answer(
        draft: RouteDraft,
        answer: dict[str, Any],
    ) -> tuple[RouteDraft, list[list[str]]]:
        payload = draft.model_dump(mode="json")
        for field in RouteDraft.model_fields:
            if field in answer:
                payload[field] = copy.deepcopy(answer[field])
        payload["pending"] = None
        payload["pending_leg"] = None
        payload["pending_legs"] = []
        payload["pending_hotel_keys"] = []
        payload["date_error"] = None
        payload["answer_error"] = None
        if "destinations" in answer:
            payload["destination_error"] = None
        refresh_keys = [
            list(item) for item in answer.get("refresh_keys", [])
            if isinstance(item, (list, tuple))
        ]
        return RouteDraft.model_validate(payload), refresh_keys

    @staticmethod
    async def _save_route_draft(
        context: dict[str, Any],
        draft: RouteDraft | None,
    ) -> None:
        callback = context.get("save_route_draft")
        payload = draft.model_dump(mode="json") if draft is not None else None
        if callable(callback):
            await callback(copy.deepcopy(payload))
        context["route_draft"] = copy.deepcopy(payload)

    @staticmethod
    def _route_date_retry_feedback(
        draft: RouteDraft,
        answer_to: Any,
        text: str = "",
        today: date | None = None,
    ) -> str | None:
        if not isinstance(answer_to, str) or not answer_to:
            return None
        pending = (draft.pending or "").removeprefix("route_")
        target = answer_to.removeprefix("route_")
        if target != pending:
            return None
        if pending in {"date_range", "start_date", "end_date"}:
            invalid = invalid_date_token_feedback(text, today or _route_today({}))
            if invalid:
                return invalid
        if pending == "origin" or pending in {"destinations", "too_many"}:
            role = "出发地" if pending == "origin" else "目的地"
            parsed = parse_route(text)
            if parsed.invalid_mentions:
                return f"暂不支持「{parsed.invalid_mentions[0]}」作为{role}，请换一个城市"
            raw = text.strip()
            if pending == "origin":
                raw = re.sub(r"^(?:我)?(?:从|由|在)?", "", raw)
                raw = re.sub(r"(?:出发|走|吧|呢|啊|的)+$", "", raw).strip()
            else:
                raw = re.sub(r"^(?:我)?(?:想)?(?:去|到|往|目的地(?:是)?)?", "", raw)
                raw = re.sub(r"(?:吧|呢|啊|玩|旅游|旅行)+$", "", raw).strip()
            if (
                raw
                and raw not in parsed.mentioned
                and raw.endswith("市")
                and re.fullmatch(r"[\u4e00-\u9fff]{2,12}", raw)
            ):
                return f"暂不支持「{raw}」作为{role}，请换一个城市"
            if pending == "origin":
                return "没认出出发城市，请直接输入城市名"
            if parsed.mentioned:
                return "没认出目的地，请直接输入城市名"
            return "没认出目的地城市，请直接输入城市名"
        return {
            "date_range": (
                "没认出出发和返程日期，请按「1月10日出发，1月15日返程」"
                "输入或用日历选择"
            ),
            "start_date": "没认出出发日期，请按「1月10日」输入或用日历选择",
            "end_date": "没认出返程日期，请按「1月15日」输入或用日历选择",
            "days_total": "没认出要玩几天，请直接告诉我天数，例如「5 天」",
            "too_few_days": "没认出要玩几天，请直接告诉我天数，例如「5 天」",
            "days_per_city": (
                "没认出每个城市各玩几天，请点上面的选项，"
                "或按「北京 3 天｜上海 2 天」输入"
            ),
            "days_mismatch": "没认出要按几天分配，请点上面的选项",
            "leg": "没认出这条要怎么处理，请点上面的选项",
            "hotel": "没认出这条要怎么处理，请点上面的选项",
            "party": "没认出人数和房型，请重新选择",
            "preferences": "没认出这个偏好，请点上面的选项或直接输入想法",
        }.get(pending)

    async def _route_resume_call(
        self,
        context: dict[str, Any],
    ) -> dict[str, str] | None:
        raw = context.get("route_draft")
        if not isinstance(raw, dict) or not raw.get("pending"):
            return None
        try:
            draft = RouteDraft.model_validate(raw)
        except ValidationError:
            await self._save_route_draft(context, None)
            return None
        text = str(context.get("user_text") or "")
        today = _route_today(context)
        context.pop("route_answer_feedback", None)
        answer = parse_route_answer(draft, text, _route_today(context))
        answer_feedback = ""
        if isinstance(answer, dict):
            raw_feedback = answer.pop("answer_feedback", None)
            if isinstance(raw_feedback, str):
                answer_feedback = raw_feedback.strip()
        if answer is None:
            checked = check_date_answer(draft, text, today)
            feedback = checked.feedback if checked is not None else None
            pending = (draft.pending or "").removeprefix("route_")
            error_field = (
                "date_error"
                if pending in {"date_range", "start_date", "end_date"}
                else "answer_error"
            )
            if feedback is None:
                feedback = self._route_date_retry_feedback(
                    draft,
                    context.get("answer_to"),
                    text,
                    today,
                )
            if feedback:
                updates: dict[str, Any] = {
                    "pending": None,
                    "date_error": None,
                    "answer_error": None,
                    **((checked.partial if checked is not None else None) or {}),
                }
                updates[error_field] = feedback
                retry = draft.model_validate(
                    draft.model_copy(update=updates).model_dump(mode="json")
                )
                context["route_draft"] = retry.model_dump(mode="json")
                context["route_answer_feedback"] = feedback
                return {
                    "id": f"host_route_resume_{uuid.uuid4().hex[:12]}",
                    "name": "delegate_route_planner",
                    "arguments": json.dumps(
                        {
                            "request": text,
                            "constraints": retry.model_dump(mode="json"),
                        },
                        ensure_ascii=False,
                    ),
                }
            # A reply that is not an answer to this question starts a fresh turn.
            await self._save_route_draft(context, None)
            return None
        merged, refresh_keys = self._merge_route_answer(draft, answer)
        # The planner also inherits from context["route_draft"]. Keep that
        # in-memory value aligned with the parsed answer; persistence remains
        # the planner's responsibility.
        context["route_draft"] = merged.model_dump(mode="json")
        context["route_refresh_keys"] = refresh_keys
        if answer_feedback:
            context["route_answer_feedback"] = answer_feedback
        return {
            "id": f"host_route_resume_{uuid.uuid4().hex[:12]}",
            "name": "delegate_route_planner",
            "arguments": json.dumps(
                {
                    "request": text,
                    "constraints": merged.model_dump(mode="json"),
                },
                ensure_ascii=False,
            ),
        }

    @staticmethod
    def _route_guide_result(
        outcome: ToolOutcome,
        city: str,
    ) -> dict[str, Any]:
        artifact = outcome.artifact
        data = artifact.data if artifact is not None and isinstance(artifact.data, dict) else {}
        raw_notes = data.get("guides")
        notes_source = raw_notes if isinstance(raw_notes, list) else []
        rows = [row for row in notes_source if isinstance(row, dict)]
        status = classify(outcome, rows)
        snapshot_date = str(data.get("snapshot_date") or "")
        notes: list[dict[str, Any]] = []
        if status == "ok":
            for row in rows:
                url = str(row.get("url") or "")
                if not re.match(r"^https?://", url, flags=re.IGNORECASE):
                    url = ""
                note: dict[str, Any] = {
                    "title": str(row.get("title") or ""),
                    "author": str(row.get("author") or ""),
                    "url": url,
                    "likes": row.get("likes") if isinstance(row.get("likes"), (int, float)) else 0,
                    "excerpt": str(row.get("snippet") or row.get("excerpt") or ""),
                }
                notes.append(note)
            if not notes:
                status = "empty"
        mapped_status = {
            "ok": "ok",
            "empty": "empty",
            "auth": "unavailable",
            "unavailable": "unavailable",
        }.get(status, "error")
        return {
            "city": city,
            "status": mapped_status,
            "snapshot_date": snapshot_date,
            "notes": notes if mapped_status == "ok" else [],
        }

    async def _perform_route_query(
        self,
        spec: _RouteQuerySpec,
        context: dict[str, Any],
        plugin_blocks: dict[str, _RoutePluginBlock],
    ) -> Any:
        failure_message = {
            "empty": "未查到可用结果",
            "error": "查询失败",
            "timeout": "查询超时",
            "auth": "需要先连接授权",
        }
        try:
            outcome = await self._call_route_query(
                spec.tool,
                spec.args,
                mount=spec.mount,
                context=context,
                refresh=spec.refresh,
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one failed query must not lose the card
            logger.warning("[route] %s query crashed: %s", spec.kind, type(exc).__name__)
            if spec.kind == "guide":
                return {
                    "city": spec.key[0],
                    "status": "error",
                    "snapshot_date": "",
                    "notes": [],
                }
            return RouteQueryResult(
                status="error",
                source=spec.source,
                demo=spec.demo,
                message="查询异常",
            )
        if outcome.error_code == "rate_limited":
            retry_after = outcome.extra.get("retry_after_s")
            if isinstance(retry_after, bool) or not isinstance(retry_after, (int, float)):
                retry_after = None
            raise _RouteRateLimited(
                retry_after,
                route_rate_limit_message(spec.source),
            )
        block: _RoutePluginBlock | None = None
        if (
            outcome.status is ToolStatus.NEEDS_AUTH
            or outcome.error_code == "quota_exceeded"
        ):
            status = "auth" if outcome.status is ToolStatus.NEEDS_AUTH else "error"
            default_message = "需要先连接授权" if status == "auth" else "查询额度已用完"
            block = plugin_blocks.setdefault(
                spec.source,
                _RoutePluginBlock(status=status, message=str(outcome.summary or default_message)),
            )
        if spec.kind == "guide":
            return self._route_guide_result(outcome, spec.key[0])

        if spec.kind == "flight":
            rows = flight_rows(outcome, spec.tool)
        elif spec.kind == "train":
            rows = tianyi_train_rows(outcome)
        else:
            rows = hotel_rows(outcome, spec.tool)
        status = classify(outcome, rows)
        artifact = outcome.artifact
        provenance = artifact.provenance if artifact is not None else {}
        demo = spec.demo or bool(provenance.get("demo"))
        cached = bool(provenance.get("cached"))
        source = str(provenance.get("plugin") or spec.source)
        if status != "ok":
            if block is not None:
                message = block.message
            elif status == "empty":
                message = {
                    "flight": "未查到航班",
                    "train": "未查到火车",
                    "hotel": "未查到酒店",
                }.get(spec.kind, "未查到结果")
            else:
                message = failure_message.get(status, "查询失败")
            return RouteQueryResult(
                status=status,
                source=source,
                demo=demo,
                cached=cached,
                message=message,
            )

        if spec.kind in {"flight", "train"}:
            priced = [
                (price, row)
                for row in rows
                if isinstance(row, dict)
                and (price := _route_price(row.get("price_cny"))) is not None
            ]
            if not priced:
                return RouteQueryResult(
                    status="empty",
                    source=source,
                    demo=demo,
                    cached=cached,
                    message=(
                        "查询结果未提供有效火车票价"
                        if spec.kind == "train"
                        else "查询结果未提供有效经济舱价格"
                    ),
                )
            price, row = min(priced, key=lambda item: item[0])
            return RouteQueryResult(
                status="ok",
                price_cny=price,
                carrier=str(row.get("airline") or row.get("carrier") or ""),
                dep_time=str(row.get("depart") or row.get("dep_time") or ""),
                arr_time=str(row.get("arrive") or row.get("arr_time") or ""),
                dep_place=str(row.get("origin") or row.get("dep_place") or ""),
                arr_place=str(row.get("dest") or row.get("arr_place") or ""),
                duration_min=row.get("duration_min"),
                url=str(row.get("link") or row.get("url") or ""),
                source=source,
                demo=demo,
                cached=cached,
            )

        priced_hotels = [
            (price, row)
            for row in rows
            if isinstance(row, dict)
            and (price := _route_price(row.get("price_cny_per_night"))) is not None
        ][:6]
        if not priced_hotels:
            return RouteQueryResult(
                status="empty",
                source=source,
                demo=demo,
                cached=cached,
                message="查询结果未提供有效每晚价格",
            )
        median = statistics.median(price for price, _ in priced_hotels)
        public_hotels = []
        for _, row in priced_hotels:
            item = {
                "name": str(row.get("name") or ""),
                "price_cny_per_night": _route_price(row.get("price_cny_per_night")),
                "area": str(row.get("area") or ""),
                "url": str(row.get("link") or row.get("url") or ""),
            }
            for source_key, target_key in (
                ("rating", "rating"),
                ("star", "star"),
            ):
                if row.get(source_key) is not None:
                    item[target_key] = row[source_key]
            image = row.get("image")
            if isinstance(image, str) and image.strip().lower().startswith(
                ("http://", "https://"),
            ):
                item["image"] = image.strip()
            summary = row.get("summary")
            if isinstance(summary, str) and summary.strip():
                item["summary"] = summary.strip()
            tags = row.get("tags")
            if isinstance(tags, list):
                clean_tags = [
                    str(tag).strip() for tag in tags if str(tag).strip()
                ][:4]
                if clean_tags:
                    item["tags"] = clean_tags
            public_hotels.append(item)
        return RouteQueryResult(
            status="ok",
            price_cny=int(median) if float(median).is_integer() else median,
            hotels=public_hotels,
            source=source,
            demo=demo,
            cached=cached,
        )

    async def _refresh_missing_route_legs(
        self,
        context: dict[str, Any],
        legs: list[dict[str, Any]],
    ) -> dict[str, RouteQueryResult]:
        """Refresh only supplied non-ok legs through the normal route query path."""
        entries = await self._deps.mount_entries(
            "transport", context.get("user_id"),
        )
        capabilities = resolve_capabilities(entries)
        results: dict[str, RouteQueryResult] = {}
        plugin_blocks: dict[str, _RoutePluginBlock] = {}
        for leg in legs:
            origin = str(leg.get("origin") or "").strip()
            dest = str(leg.get("dest") or "").strip()
            travel_date = str(leg.get("date") or "").strip()
            key = str(leg.get("key") or f"{origin}-{dest}-{travel_date}")
            mode = "train" if leg.get("mode") == "train" else "flight"
            tool = (
                capabilities.train
                if mode == "train" and capabilities is not None
                else capabilities.flight if capabilities is not None else None
            )
            if not origin or not dest or not travel_date or tool is None:
                results[key] = RouteQueryResult(
                    status="unavailable",
                    message=(
                        "当前没有可用的火车查询插件"
                        if mode == "train"
                        else "当前没有可用的机票查询插件"
                    ),
                )
                continue
            source = tool_plugin(tool)
            spec = _RouteQuerySpec(
                kind=mode,
                key=(
                    ("train", origin, dest, travel_date)
                    if mode == "train" else (origin, dest, travel_date)
                ),
                tool=tool,
                args=(
                    train_args(tool, {
                        "origin": origin, "dest": dest, "date": travel_date,
                    })
                    if mode == "train" else flight_args(tool, {
                        "origin": origin, "dest": dest, "date": travel_date,
                    })
                ),
                source=source,
                demo=source == "flight-hotel-mock",
                mount="transport",
                refresh=True,
            )
            blocked = plugin_blocks.get(source)
            if blocked is not None:
                results[key] = self._blocked_route_result(spec, blocked)
                continue
            try:
                result = await self._perform_route_query(
                    spec, context, plugin_blocks,
                )
            except _RouteRateLimited as limited:
                plugin_blocks[source] = _RoutePluginBlock(
                    status="rate_limited",
                    message=limited.message,
                )
                result = RouteQueryResult(
                    status="rate_limited",
                    source=source,
                    demo=spec.demo,
                    message=limited.message,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[route] retry query crashed: %s", type(exc).__name__,
                )
                result = RouteQueryResult(
                    status="error",
                    source=source,
                    demo=spec.demo,
                    message="查询异常",
                )
            results[key] = result
        return results

    @staticmethod
    def _blocked_route_result(
        spec: _RouteQuerySpec,
        block: _RoutePluginBlock,
    ) -> Any:
        if spec.kind == "guide":
            return {
                "city": spec.key[0],
                "status": "unavailable" if block.status == "auth" else "error",
                "snapshot_date": "",
                "notes": [],
            }
        return RouteQueryResult(
            status=(
                "auth"
                if block.status == "auth"
                else "rate_limited"
                if block.status == "rate_limited"
                else "error"
            ),
            source=spec.source,
            demo=spec.demo,
            message=block.message,
        )

    @staticmethod
    def _rate_limited_route_result(
        spec: _RouteQuerySpec,
        message: str | None = None,
    ) -> Any:
        if spec.kind == "guide":
            return {
                "city": spec.key[0],
                "status": "error",
                "snapshot_date": "",
                "notes": [],
            }
        return RouteQueryResult(
            status="rate_limited",
            source=spec.source,
            demo=spec.demo,
            message=message or route_rate_limit_message(spec.source),
        )


def _field(obj: Any, name: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _clip_text(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    if len(text) <= limit:
        return text
    return text[:max(1, limit - 1)].rstrip() + "…"


def _format_cost(value: Any) -> str:
    try:
        cost = float(value or 0)
    except (TypeError, ValueError):
        cost = 0.0
    if cost.is_integer():
        return str(int(cost))
    return f"{cost:.1f}"


def _itinerary_digest(itinerary: Any) -> str:
    title = _clip_text(_field(itinerary, "title", "") or "未命名行程", 60)
    total = _format_cost(_field(itinerary, "total_cost_estimate", 0))
    lines = [f"行程摘要：《{title}》；总费用 ¥{total}"]
    days = list(_field(itinerary, "days", []) or [])
    for day in days:
        day_index = _field(day, "day_index", 0)
        theme = _clip_text(_field(day, "theme", "") or "未安排", 20)
        date_text = _clip_text(_field(day, "date", None) or "日期未定", 20)
        city = _clip_text(_field(day, "city", "") or "", 12)
        label = f"{city} {theme}" if city else theme
        prefix = f"第{day_index}天 {label}（{date_text}）"
        items = list(_field(day, "items", []) or [])
        chosen: list[str] = []
        for item in items[:_DIGEST_MAX_ITEMS]:
            name = _clip_text(_field(item, "name", "") or "未命名", 22)
            time_text = _clip_text(_field(item, "time", "") or "", 12)
            piece = _clip_text(f"{time_text} {name}".strip(), 28)
            candidate = [*chosen, piece]
            suffix = f"；…等 {len(items)} 项" if len(candidate) < len(items) else ""
            line = prefix + "：" + "、".join(candidate) + suffix
            if len(line) > _DIGEST_DAY_LIMIT:
                if chosen:
                    break
                budget = max(1, _DIGEST_DAY_LIMIT - len(prefix) - len(suffix) - 1)
                piece = _clip_text(piece, budget)
            chosen.append(piece)
        line = prefix
        if chosen:
            line += "：" + "、".join(chosen)
        if len(chosen) < len(items):
            line += f"；…等 {len(items)} 项"
        lines.append(line)
    lines.append("以上行程卡片已展示给用户；摘要已足够直接回答，无需再次读取卡片。")
    return "\n".join(lines)


def _elapsed_ms(started: float) -> int:
    return max(1, int((time.monotonic() - started) * 1000))
