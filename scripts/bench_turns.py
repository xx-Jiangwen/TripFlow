#!/usr/bin/env python3
"""Run the fixed 12-turn token benchmark against a running TripFlow backend.

This script makes real model calls and consumes provider quota. It is
intentionally not part of CI. Pass ``--cleanup`` to remove only the throwaway
``@example.invalid`` account created by this run.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import secrets
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.metrics_report import format_report  # noqa: E402
from src.observability.trace import TurnTraceStore, aggregate_traces  # noqa: E402
from src.trips.db import close_pool, create_pool  # noqa: E402

SINGLE_TURNS = (
    "你好，你能帮我做什么？",
    "帮我查上海到东京的航班",
    "东京有哪些适合第一次游客的景点？",
    "北京到上海的高铁怎么查？",
    "我旅行喜欢慢节奏，不爱早起。",
    "东京有哪些公园？",
)
CONVERSATION_TURNS = (
    "帮我规划一个东京三日游",
    "帮我保存这个行程",
    "确认保存",
    "把第二天午餐换成拉面",
    "这个安排里哪天最适合看日落？",
    "换个话题，介绍一下大阪的美食。",
)


def _events(text: str) -> list[tuple[str, dict[str, Any]]]:
    events: list[tuple[str, dict[str, Any]]] = []
    event: str | None = None
    for line in text.splitlines():
        if line.startswith("event: "):
            event = line[7:]
        elif line.startswith("data: ") and event is not None:
            try:
                data = json.loads(line[6:])
            except json.JSONDecodeError:
                data = {}
            events.append((event, data if isinstance(data, dict) else {}))
    return events


async def _register(client: httpx.AsyncClient, base_url: str) -> tuple[str, str]:
    email = f"bench-{uuid.uuid4().hex[:12]}@example.invalid"
    password = secrets.token_urlsafe(24)
    response = await client.post(
        f"{base_url}/api/auth/register",
        json={"email": email, "password": password},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )
    response.raise_for_status()
    return email, str(response.json()["user_id"])


async def _cleanup(pool: Any, user_id: str) -> dict[str, int]:
    deleted: dict[str, int] = {}
    async with pool.acquire() as connection:
        try:
            async with connection.cursor() as cursor:
                await cursor.execute(
                    "SELECT TABLE_NAME FROM information_schema.COLUMNS "
                    "WHERE TABLE_SCHEMA=DATABASE() AND COLUMN_NAME='user_id' "
                    "ORDER BY TABLE_NAME"
                )
                tables = [str(row["TABLE_NAME"]) for row in await cursor.fetchall()]
                tables.sort(key=lambda name: name == "users")
                await cursor.execute("SET FOREIGN_KEY_CHECKS=0")

                # Child rows without a user_id are owned through their trip.
                for table in ("itinerary_items", "itinerary_days", "travel_documents"):
                    try:
                        await cursor.execute(
                            f"DELETE child FROM `{table}` child "
                            "JOIN trips parent ON "
                            + (
                                "child.trip_id=parent.trip_id "
                                if table != "itinerary_days"
                                else "child.trip_id=parent.trip_id "
                            )
                            + "WHERE parent.user_id=%s",
                            (user_id,),
                        )
                        if cursor.rowcount:
                            deleted[table] = int(cursor.rowcount)
                    except Exception:
                        # Older schemas may not have every optional child table.
                        pass

                for table in tables:
                    await cursor.execute(
                        f"DELETE FROM `{table}` WHERE user_id=%s", (user_id,),
                    )
                    if cursor.rowcount:
                        deleted[table] = int(cursor.rowcount)
                await cursor.execute("SET FOREIGN_KEY_CHECKS=1")
            await connection.commit()
        finally:
            await connection.rollback()
    return deleted


async def run(args: argparse.Namespace) -> int:
    timeout = httpx.Timeout(args.timeout_s)
    async with httpx.AsyncClient(timeout=timeout) as client:
        email, user_id = await _register(client, args.base_url.rstrip("/"))
        print(f"Account: {email} ({user_id})")
        session_id: str | None = None
        turn_labels: list[str] = []
        for index, prompt in enumerate(SINGLE_TURNS, 1):
            turn_labels.append(f"single-{index}")
            response = await client.post(
                f"{args.base_url.rstrip('/')}/api/agent/chat",
                json={"message": prompt},
                headers={"X-Requested-With": "XMLHttpRequest"},
            )
            response.raise_for_status()
            events = _events(response.text)
            terminal = next(
                ((name, data) for name, data in reversed(events)
                 if name in {"done", "error"}),
                ("error", {"code": "missing_terminal_event"}),
            )
            print(
                f"{turn_labels[-1]} prompt={prompt!r} "
                f"outcome={terminal[0]}:{terminal[1].get('reason') or terminal[1].get('code') or '-'}"
            )

        for index, prompt in enumerate(CONVERSATION_TURNS, 1):
            turn_labels.append(f"conversation-{index}")
            body: dict[str, Any] = {"message": prompt}
            if session_id:
                body["session_id"] = session_id
            response = await client.post(
                f"{args.base_url.rstrip('/')}/api/agent/chat",
                json=body,
                headers={"X-Requested-With": "XMLHttpRequest"},
            )
            response.raise_for_status()
            events = _events(response.text)
            session_id = next(
                (
                    str(data["session_id"])
                    for name, data in events
                    if name == "session" and data.get("session_id")
                ),
                session_id,
            )
            terminal = next(
                ((name, data) for name, data in reversed(events)
                 if name in {"done", "error"}),
                ("error", {"code": "missing_terminal_event"}),
            )
            print(
                f"{turn_labels[-1]} prompt={prompt!r} "
                f"outcome={terminal[0]}:{terminal[1].get('reason') or terminal[1].get('code') or '-'}"
            )

    pool = await create_pool()
    try:
        rows = await TurnTraceStore(pool).rows(user_id=user_id, days=1)
        print()
        print(format_report(aggregate_traces(rows), days=1, user=email))
        print()
        print("Turns:")
        for label, row in zip(turn_labels, rows, strict=False):
            print(
                f"  {label}: tokens={row.get('total_tokens')} "
                f"calls={row.get('llm_calls')} "
                f"duration_ms={row.get('duration_ms')} "
                f"outcome={row.get('outcome')}"
            )
        if len(rows) != len(turn_labels):
            print(
                f"  warning: expected {len(turn_labels)} trace rows, found {len(rows)}",
                file=sys.stderr,
            )
        if args.cleanup:
            deleted = await _cleanup(pool, user_id)
            print()
            print("Cleanup:", json.dumps(deleted, sort_keys=True))
    finally:
        await close_pool(pool)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="Backend URL, e.g. http://127.0.0.1:8010")
    parser.add_argument("--cleanup", action="store_true", help="Delete the throwaway account after reporting")
    parser.add_argument("--timeout-s", type=float, default=500.0)
    args = parser.parse_args()
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
