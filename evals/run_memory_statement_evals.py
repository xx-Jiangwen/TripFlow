#!/usr/bin/env python
"""Offline rule coverage report for the 48-statement fixture (Stage 2A.6).

No model or network call.  Exits non-zero when there is any wrong hit: a hit
where ``null`` was expected, or a hit with the wrong category/value/polarity.
Misses on the 20 paraphrase statements are expected (2B measures the parser).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.memory.rules import (  # noqa: E402
    canonical_key,
    explicit_memories,
    human_value,
    polarity,
)

DEFAULT_STATEMENTS = (
    ROOT / "evals" / "fixtures_memory_semantic" / "statements.json"
)


def expected_canonical(exp: dict[str, Any] | None) -> tuple[str, str, str] | None:
    if not exp:
        return None
    category = str(exp["category"])
    value = exp["value"]
    pol = str(exp["polarity"])
    if category == "diet":
        shape: Any = (
            {"accepts": value} if pol == "positive" else {"restriction": value}
        )
    elif category == "mobility":
        shape = {"limitation": value}
    elif category == "interest":
        shape = {"description": value}
        if pol == "negative":
            shape["polarity"] = "negative"
    elif category == "home":
        shape = {"description": value}
    elif category == "companion":
        shape = {"description": value}
    elif category == "pace":
        shape = {"preference": value}
    else:
        shape = value
    key = canonical_key(category, shape)
    return (category, key or "", pol)


def actual_canonical(item: Any) -> tuple[str, str, str]:
    return (
        item.category,
        canonical_key(item.category, item.value) or "",
        polarity(item.category, item.value),
    )


def run_report(statements: list[dict[str, Any]]) -> dict[str, Any]:
    correct_hits: list[str] = []
    wrong_hits: list[str] = []
    misses: list[str] = []
    correct_rejections: list[str] = []
    details: list[dict[str, Any]] = []
    for row in statements:
        found = explicit_memories(row["text"])
        expected = expected_canonical(row.get("expected"))
        actual = actual_canonical(found[0]) if found else None
        verdict = ""
        if expected is None:
            if not found:
                verdict = "correct_rejection"
                correct_rejections.append(row["id"])
            else:
                verdict = "wrong_hit"
                wrong_hits.append(row["id"])
        else:
            if not found:
                verdict = "miss"
                misses.append(row["id"])
            elif len(found) != 1 or actual != expected:
                verdict = "wrong_hit"
                wrong_hits.append(row["id"])
            else:
                verdict = "correct_hit"
                correct_hits.append(row["id"])
        details.append({
            "id": row["id"],
            "text": row["text"],
            "verdict": verdict,
            "expected": expected,
            "actual": actual,
            "count": len(found),
            "actual_display": (
                f"{found[0].category}:{human_value(found[0].category, found[0].value)}"
                f"({polarity(found[0].category, found[0].value)})"
                if found else "null"
            ),
        })
    return {
        "correct_hits": correct_hits,
        "wrong_hits": wrong_hits,
        "misses": misses,
        "correct_rejections": correct_rejections,
        "details": details,
    }


def render(report: dict[str, Any]) -> str:
    lines = [
        "Memory statement rules - offline coverage report",
        f"  correct hits:      {len(report['correct_hits'])}",
        f"  wrong hits:        {len(report['wrong_hits'])}",
        f"  misses:            {len(report['misses'])}",
        f"  correct rejections:{len(report['correct_rejections']):>3}",
        "",
    ]
    for title, ids in (
        ("Correct hits", report["correct_hits"]),
        ("Wrong hits", report["wrong_hits"]),
        ("Misses (rule gaps)", report["misses"]),
        ("Correct rejections", report["correct_rejections"]),
    ):
        lines.append(f"{title}:")
        if not ids:
            lines.append("  (none)")
        for item in report["details"]:
            if item["id"] not in ids:
                continue
            lines.append(
                f"  {item['id']}  {item['text']}  -> {item['actual_display']}"
            )
        lines.append("")
    return "\n".join(lines).rstrip()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--statements", type=Path, default=DEFAULT_STATEMENTS)
    args = parser.parse_args(argv)
    statements = json.loads(args.statements.read_text(encoding="utf-8"))
    report = run_report(statements)
    print(render(report))
    return 1 if report["wrong_hits"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
