#!/usr/bin/env python
"""Measure first-token latency with the parse flag off/on on a test backend.

Starts a backend on a non-shared port (default 8781/8782) against the test
database with deterministic main/resolver fakes; only the parse fallback calls
the real chat model when the flag is on.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _test_dsn() -> str:
    from src.trips import db as trip_db

    explicit = os.getenv("TRIPFLOW_TEST_MYSQL_DSN")
    if explicit and explicit.strip():
        return explicit.strip()
    base = trip_db.resolve_dsn()
    return re.sub(r"/[^/?]+(\?|$)", r"/tripflow_test\1", base, count=1)


async def _ensure_test_db(dsn: str) -> None:
    import aiomysql

    from src.trips import db as trip_db
    from src.trips.migrate import apply_migrations

    kw = trip_db.parse_dsn(dsn)
    dbname = kw.pop("db")
    conn = await aiomysql.connect(**kw, autocommit=True, charset="utf8mb4")
    try:
        async with conn.cursor() as cur:
            await cur.execute(
                f"CREATE DATABASE IF NOT EXISTS `{dbname}` "
                "DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci"
            )
    finally:
        conn.close()
    pool = await trip_db.create_pool(dsn)
    try:
        await apply_migrations(pool)
    finally:
        await trip_db.close_pool(pool)


def _wait_port(port: int, timeout: float = 20.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"test backend on port {port} did not start")


async def _run_once(port: int, user: str, message: str) -> float:
    started = time.perf_counter()
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}") as client:
        first_token_ms: float | None = None
        async with client.stream(
            "POST", "/api/agent/chat",
            headers={
                "X-Requested-With": "XMLHttpRequest",
                "X-User-Id": user,
            },
            json={"message": message},
            timeout=60.0,
        ) as response:
            if response.status_code != 200:
                raise RuntimeError(f"latency turn returned HTTP {response.status_code}")
            async for line in response.aiter_lines():
                if line.startswith("event: text_delta") and first_token_ms is None:
                    first_token_ms = (time.perf_counter() - started) * 1000.0
                if line.startswith("event: done"):
                    break
    if first_token_ms is None:
        raise RuntimeError("latency turn emitted no text_delta")
    return first_token_ms


async def _measure_flag(
    *, flag: bool, port: int, dsn: str, runs: int, message: str,
) -> list[float]:
    env = dict(os.environ)
    env.update({
        "TRIPFLOW_ENV": "dev",
        "TRIPFLOW_MYSQL_DSN": dsn,
        "TRIPFLOW_EMBEDDING_PROVIDER": "none",
        "TRIPFLOW_ES_INDEX_PREFIX": "tripflow_test_latency_",
        "ES_URL": "http://127.0.0.1:9",
        "TRIPFLOW_SEMANTIC_LLM_PARSE": "1" if flag else "0",
        "TRIPFLOW_SEMANTIC_LLM_RELATION": "0",
        "TRIPFLOW_MAINTENANCE": "0",
        "TRIPFLOW_SEMANTIC_NEAR": "0.40",
        "TRIPFLOW_SEMANTIC_SAME": "0.86",
    })
    proc = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "evals.latency_app:app",
            "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning",
        ],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        _wait_port(port)
        values: list[float] = []
        for index in range(runs):
            values.append(await _run_once(
                port, f"latency-{'on' if flag else 'off'}-{index}-{int(time.time())}",
                message,
            ))
        return values
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


async def run(*, runs: int, message: str) -> int:
    dsn = _test_dsn()
    await _ensure_test_db(dsn)
    off = await _measure_flag(
        flag=False, port=8781, dsn=dsn, runs=runs, message=message,
    )
    on = await _measure_flag(
        flag=True, port=8782, dsn=dsn, runs=runs, message=message,
    )
    print(json.dumps({
        "message": message,
        "runs": runs,
        "parse_off_first_token_ms": [round(value, 1) for value in off],
        "parse_on_first_token_ms": [round(value, 1) for value in on],
    }, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--message", default="海鲜我一概不碰")
    args = parser.parse_args(argv)
    return asyncio.run(run(runs=args.runs, message=args.message))


if __name__ == "__main__":
    raise SystemExit(main())
