#!/usr/bin/env python3
"""Print the same turn aggregates as ``GET /api/agent/metrics``.

The MySQL DSN follows the other operational scripts: ``TRIPFLOW_MYSQL_DSN``
(or ``MYSQL_DSN``) first, then the repository's config/default resolution.
Percentiles are computed in Python so the CLI and API use identical math.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.observability.trace import TurnTraceStore, aggregate_traces  # noqa: E402
from src.memory.outbox import outbox_stats  # noqa: E402
from src.memory.search import index_config  # noqa: E402
from src.trips.db import close_pool, create_pool  # noqa: E402


def _value(value: Any, *, percent: bool = False, decimals: int = 2) -> str:
    if value is None:
        return "n/a"
    if percent:
        return f"{float(value) * 100:.1f}%"
    if isinstance(value, float):
        return f"{value:.{decimals}f}"
    return str(value)


def format_report(
    summary: dict[str, Any],
    *,
    days: int,
    user: str | None,
    outbox: dict[str, Any] | None = None,
) -> str:
    owner = user or "all users"
    lines = [
        f"Agent turn metrics - last {days} days - {owner}",
        "+---------------------------+------------------------------+",
        "| metric                    | value                        |",
        "+---------------------------+------------------------------+",
    ]
    metrics = [
        ("turns", _value(summary.get("turns"))),
        ("completion_rate", _value(summary.get("completion_rate"), percent=True)),
        ("first_token_ms p50", _value(summary.get("first_token_ms_p50"))),
        ("first_token_ms p95", _value(summary.get("first_token_ms_p95"))),
        ("duration_ms p50", _value(summary.get("duration_ms_p50"))),
        ("duration_ms p95", _value(summary.get("duration_ms_p95"))),
        ("tokens_per_turn average", _value(summary.get("tokens_per_turn_average"))),
        ("tokens_per_turn p95", _value(summary.get("tokens_per_turn_p95"))),
        ("tool_success_rate", _value(summary.get("tool_success_rate"), percent=True)),
        ("tool_failure_rate", _value(summary.get("tool_failure_rate"), percent=True)),
    ]
    for name, value in metrics:
        lines.append(f"| {name:<25} | {value:<28} |")
    lines.extend([
        "+---------------------------+------------------------------+",
        f"Samples: duration={summary.get('turns', 0)}, "
        f"tokens={summary.get('token_samples', 0)}, tools={summary.get('tool_samples', 0)}",
        f"Percentiles: {summary.get('percentile_method', 'unknown')}",
        "",
        "By outcome:",
    ])
    outcomes = summary.get("by_outcome") or {}
    if outcomes:
        lines.extend(f"  {name}: {count}" for name, count in outcomes.items())
    else:
        lines.append("  n/a")
    lines.append("")
    lines.append("By model:")
    models = summary.get("by_model") or {}
    if models:
        for name, row in models.items():
            lines.append(
                f"  {name}: calls={row.get('calls', 0)}, "
                f"total_tokens={_value(row.get('total_tokens'))}"
            )
    else:
        lines.append("  n/a")
    lines.append("")
    lines.append("Tokens by purpose:")
    purposes = summary.get("tokens_by_purpose") or {}
    if purposes:
        for name, row in purposes.items():
            lines.append(
                f"  {name}: calls={row.get('calls', 0)}, "
                f"tokens={_value(row.get('total_tokens'))}"
            )
    else:
        lines.append("  n/a")
    lines.append("")
    lines.append("Prompt breakdown average per turn:")
    breakdown = summary.get("prompt_breakdown_average") or {}
    if breakdown:
        for name, value in breakdown.items():
            lines.append(f"  {name}: {_value(value)}")
    else:
        lines.append("  n/a")
    lines.append("")
    lines.append("Tools by status:")
    statuses = summary.get("tool_by_status") or {}
    if statuses:
        lines.extend(f"  {name}: {count}" for name, count in statuses.items())
    else:
        lines.append("  n/a")
    outbox = outbox or {}
    age = outbox.get("oldest_pending_age_s")
    age_text = "n/a" if age is None else f"{float(age):.1f}"
    lines.extend([
        "",
        "Outbox:",
        f"  pending: {outbox.get('pending', 'n/a')}",
        f"  dead: {outbox.get('dead', 'n/a')}",
        f"  oldest_pending_age_s: {age_text}",
    ])
    lines.extend([
        "",
        "Definitions:",
        "  first response = accepted request to first text_delta (not session/tool/card events)",
        "  completion rate = outcome=completed rows / all turn rows",
        "  tokens/turn = total_tokens average over rows with known usage; unknown usage is excluded",
        "  tool success = tool spans with status=OK / all tool spans, including delegates and children",
        "  gate outcomes NEEDS_AUTH and DENIED count as non-success; failure rate = TIMEOUT+ERROR / all spans",
        "  percentiles = Python linear interpolation at rank=(n-1)*p/100",
        "Real-run evidence still required:",
        "  actual latency/token/tool values and each real provider's stream-usage support",
    ])
    return "\n".join(lines)


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=7, help="Trailing window (1-365)")
    parser.add_argument("--user", help="Only this user's rows; omit for all users")
    args = parser.parse_args()
    if args.days < 1 or args.days > 365:
        parser.error("--days must be between 1 and 365")

    pool = await create_pool()
    try:
        rows = await TurnTraceStore(pool).rows(user_id=args.user, days=args.days)
        outbox = await outbox_stats(
            pool, max_attempts=int(index_config()["max_attempts"]),
        )
    finally:
        await close_pool(pool)
    print(
        format_report(
            aggregate_traces(rows), days=args.days, user=args.user, outbox=outbox,
        )
    )


if __name__ == "__main__":
    asyncio.run(main())
