#!/usr/bin/env python3
"""Capture real Tianyi route-query responses for local tests.

This is the only command that makes real transport requests. Run it in the
worktree after configuring the worktree's ``.env`` and a Tianyi credential for
the requested account. Responses are appended to
``data/tianyi_capture/capture.jsonl`` by ``PluginHost``.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from src.agent.router import build_plugin_host  # noqa: E402
from src.agent.route_plan import RouteDraft, build_candidates, query_plan  # noqa: E402
from src.agent.route_tools import (  # noqa: E402
    TIANYI_FLIGHT,
    TIANYI_HOTEL,
    TIANYI_TRAIN,
    flight_args,
    hotel_args,
    resolve_capabilities,
    train_args,
)
from src.plugin_host.outcome import ToolOutcome, ToolStatus  # noqa: E402
from src.plugin_host.registry import get_registry_for_user  # noqa: E402
from src.plugin_host.runtime import close_remote_sessions  # noqa: E402
from src.trips import db as trip_db  # noqa: E402

DEFAULT_CAPTURE_DIR = ROOT / "data" / "tianyi_capture"
_SEPARATORS = re.compile(r"[\s,，、/]+")


@dataclass
class CaptureRun:
    planned: int
    attempted: int
    flight_queries: int
    hotel_queries: int
    train_queries: int
    statuses: dict[str, int] = field(default_factory=dict)
    blocked: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _split_values(values: list[str]) -> list[str]:
    return [
        item
        for value in values
        for item in _SEPARATORS.split(str(value).strip())
        if item
    ]


def build_route_draft(
    args: argparse.Namespace | SimpleNamespace,
    *,
    today: date | None = None,
) -> RouteDraft:
    destinations = _split_values(list(args.destinations))
    try:
        start_date = date.fromisoformat(str(args.start_date))
    except ValueError as exc:
        raise ValueError("--start-date 必须是 YYYY-MM-DD") from exc
    reference_date = today or date.today()
    if start_date < reference_date:
        raise ValueError(
            f"--start-date 不能早于今天（{reference_date.isoformat()}）",
        )
    try:
        split = [int(value) for value in _split_values(list(args.split))]
    except ValueError as exc:
        raise ValueError("--split 必须是正整数列表") from exc
    days = int(args.days)
    if not 1 <= len(destinations) <= 3:
        raise ValueError("--destinations 需要 1–3 个城市")
    if not 1 <= days <= 30:
        raise ValueError("--days 需要在 1–30 之间")
    if len(split) != len(destinations):
        raise ValueError("--split 的数量必须与去重后的目的地数量一致")
    if sum(split) != days:
        raise ValueError("--split 的天数之和必须等于 --days")
    draft = RouteDraft(
        origin=args.origin,
        destinations=destinations,
        days_total=days,
        start_date=start_date,
        days_per_city=split,
    )
    if len(draft.destinations or []) != len(split) or not build_candidates(draft):
        raise ValueError("路线约束无法生成候选方案，请检查出发地、目的地和天数分配")
    return draft


def start_date_notice(start_date: date, today: date) -> str | None:
    ahead_days = (start_date - today).days
    if ahead_days > 300:
        return (
            f"提醒：出发日期比今天晚 {ahead_days} 天，"
            "可能超出航司预售期。"
        )
    return None


def _train_samples(value: str) -> int | None:
    if value.strip().lower() == "all":
        return None
    try:
        count = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("--train-samples 需要正整数或 all") from exc
    if count < 1:
        raise argparse.ArgumentTypeError("--train-samples 需要正整数或 all")
    return count


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="调用真实天翼工具并录制多城市路线查询，默认写入 data/tianyi_capture/capture.jsonl",
    )
    parser.add_argument("--origin", required=True, help="出发城市")
    parser.add_argument(
        "--destinations", nargs="+", required=True, metavar="城市",
        help="1–3 个目的地；推荐用空格分隔",
    )
    parser.add_argument("--days", type=int, required=True, help="总游玩天数")
    parser.add_argument("--start-date", required=True, help="出发日期 YYYY-MM-DD")
    parser.add_argument(
        "--split", nargs="+", required=True, metavar="天数",
        help="按目的地顺序的每城天数，如 3 3 4",
    )
    parser.add_argument(
        "--train-samples",
        type=_train_samples,
        default=3,
        metavar="N|all",
        help="取计划中前 N 个航段查火车；all 表示全部，默认 3",
    )
    parser.add_argument(
        "--user-email",
        help="持有天翼凭据的账号邮箱；省略时读取 TRIPFLOW_CAPTURE_USER_ID",
    )
    return parser.parse_args(argv)


async def resolve_user_id(pool: Any, user_email: str | None) -> str:
    email = (user_email or "").strip().lower()
    if email:
        async with pool.acquire() as connection:
            try:
                async with connection.cursor() as cursor:
                    await cursor.execute(
                        "SELECT user_id FROM users WHERE email=%s",
                        (email,),
                    )
                    row = await cursor.fetchone()
                await connection.commit()
            finally:
                await connection.rollback()
        user_id = row.get("user_id") if isinstance(row, dict) else (row[0] if row else None)
        if not user_id:
            raise ValueError("没有找到 --user-email 对应的账号")
        return str(user_id)
    user_id = (os.getenv("TRIPFLOW_CAPTURE_USER_ID") or "").strip()
    if not user_id:
        raise ValueError("请传 --user-email，或在环境中设置 TRIPFLOW_CAPTURE_USER_ID")
    return user_id


async def capture_route_queries(
    host: Any,
    draft: RouteDraft,
    *,
    user_id: str,
    refresh: bool = True,
    on_result: Any = None,
    train_samples: int | None = 3,
) -> CaptureRun:
    if train_samples is not None and train_samples < 1:
        raise ValueError("train_samples 必须是正整数或 None")
    entries = await host.tools_for_async("transport", user_id=user_id)
    capabilities = resolve_capabilities(entries)
    if capabilities is None:
        raise RuntimeError("没有可用的机票查询插件")
    if (
        capabilities.flight != TIANYI_FLIGHT
        or capabilities.hotel != TIANYI_HOTEL
        or capabilities.train != TIANYI_TRAIN
    ):
        raise RuntimeError("捕获脚本只允许调用天翼出行的机票、酒店和火车工具")

    candidates = build_candidates(draft)
    if not candidates:
        raise ValueError("路线约束无法生成候选方案")
    plan = query_plan(candidates)
    queries: list[tuple[str, str, dict[str, Any], tuple[str, ...]]] = [
        (
            "flight",
            TIANYI_FLIGHT,
            flight_args(
                TIANYI_FLIGHT,
                {"origin": origin, "dest": destination, "date": travel_date},
            ),
            ("flight", origin, destination, travel_date),
        )
        for origin, destination, travel_date in plan.flights
    ]
    queries.extend(
        (
            "hotel",
            TIANYI_HOTEL,
            hotel_args(
                TIANYI_HOTEL,
                {"city": city, "checkin": checkin, "checkout": checkout},
            ),
            ("hotel", city, checkin, checkout),
        )
        for city, checkin, checkout in plan.hotels
    )
    # Capture corresponding train samples from the leading flight keys. Route
    # comparisons do not call trains unless a flight is missing; a small
    # sample is enough to verify Tianyi's fields without spending the whole
    # quota. Keep trains last so flight/hotel quota is used first.
    train_keys = (
        plan.flights
        if train_samples is None
        else plan.flights[:train_samples]
    )
    queries.extend(
        (
            "train",
            TIANYI_TRAIN,
            train_args(
                TIANYI_TRAIN,
                {"origin": origin, "dest": destination, "date": travel_date},
            ),
            ("train", origin, destination, travel_date),
        )
        for origin, destination, travel_date in train_keys
    )

    statuses: dict[str, int] = {}
    attempted = 0
    flight_count = 0
    hotel_count = 0
    train_count = 0
    blocked: str | None = None
    for kind, tool, args, label in queries:
        outcome: ToolOutcome = await host.call(
            tool,
            args,
            mount="transport",
            user_id=user_id,
            refresh=refresh,
        )
        attempted += 1
        if kind == "flight":
            flight_count += 1
        elif kind == "hotel":
            hotel_count += 1
        else:
            train_count += 1
        status = (
            outcome.status.value
            if isinstance(outcome.status, ToolStatus)
            else str(outcome.status)
        )
        statuses[status] = statuses.get(status, 0) + 1
        if on_result is not None:
            on_result(label, outcome)
        if outcome.status is ToolStatus.NEEDS_AUTH:
            blocked = "鉴权失败，已停止后续查询"
            break
        if outcome.error_code == "quota_exceeded":
            blocked = "额度已用完，已停止后续查询"
            break
    return CaptureRun(
        planned=len(queries),
        attempted=attempted,
        flight_queries=flight_count,
        hotel_queries=hotel_count,
        train_queries=train_count,
        statuses=statuses,
        blocked=blocked,
    )


def _print_result(label: tuple[str, ...], outcome: ToolOutcome) -> None:
    kind = label[0]
    subject = "→".join(label[1:3]) if kind in {"flight", "train"} else label[1]
    status = outcome.status.value if isinstance(outcome.status, ToolStatus) else str(outcome.status)
    suffix = f" ({outcome.error_code})" if outcome.error_code else ""
    print(f"[{status}] {kind} {subject}{suffix}")


async def run(args: argparse.Namespace) -> int:
    today = date.today()
    draft = build_route_draft(args, today=today)
    assert draft.start_date is not None
    notice = start_date_notice(draft.start_date, today)
    if notice:
        print(notice)
    # Match normal backend startup: the worktree's .env supplies the DB and
    # credential-encryption settings, without printing either value.
    load_dotenv(ROOT / ".env")
    os.environ.setdefault("TRIPFLOW_CAPTURE_DIR", str(DEFAULT_CAPTURE_DIR))
    pool = None
    try:
        pool = await trip_db.create_pool()
        user_id = await resolve_user_id(pool, args.user_email)
        registry = await get_registry_for_user(user_id)
        host = build_plugin_host(registry, pool)
        result = await capture_route_queries(
            host,
            draft,
            user_id=user_id,
            refresh=True,
            on_result=_print_result,
            train_samples=args.train_samples,
        )
        capture_dir = Path(
            (os.getenv("TRIPFLOW_CAPTURE_DIR") or str(DEFAULT_CAPTURE_DIR)).strip()
        ).expanduser()
        print(
            f"计划 {result.planned} 次，已录制 {result.attempted} 次"
            f"（机票 {result.flight_queries}，酒店 {result.hotel_queries}，"
            f"火车样本 {result.train_queries}）。"
        )
        print(f"录制文件：{(capture_dir / 'capture.jsonl').resolve()}")
        if result.blocked:
            print(result.blocked, file=sys.stderr)
            return 2
        return 0
    finally:
        await close_remote_sessions()
        if pool is not None:
            await trip_db.close_pool(pool)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        return asyncio.run(run(args))
    except (RuntimeError, ValueError) as exc:
        print(f"捕获失败：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
