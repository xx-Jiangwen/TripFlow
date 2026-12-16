#!/usr/bin/env python
"""Offline/live evals for Stage 2B model-assisted parsing and relation (§2B.3).

Default mode reads ``llm_relations.json`` and ``llm_parse.json`` and makes no
network calls.  ``--live --record`` runs the classifier/parser once and writes
the recorded outputs (36 relation + 76 parse calls).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections import Counter
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from evals.run_memory_semantic_evals import DEFAULT_PAIRS, canonicalize_text, load_pairs  # noqa: E402
from evals.run_memory_statement_evals import (  # noqa: E402
    DEFAULT_STATEMENTS,
    actual_canonical,
    expected_canonical,
)
from src.memory.rules import (  # noqa: E402
    MULTI_VALUED_CATEGORIES,
    canonical_phrase,
    explicit_memories,
    human_value,
    parse_prefilter,
    parse_trigger_clauses,
    polarity,
    split_clauses,
)
from src.memory.semantic_llm import (  # noqa: E402
    PARSE_PROMPT_VERSION,
    RELATION_PROMPT_VERSION,
    request_parse_json,
    request_relation_json,
    validate_parse_response,
    validate_relation_response,
)

FIXTURE_DIR = ROOT / "evals" / "fixtures_memory_semantic"
DEFAULT_RELATIONS = FIXTURE_DIR / "llm_relations.json"
DEFAULT_PARSE = FIXTURE_DIR / "llm_parse.json"
RELATION_LABELS = ("same", "compatible", "conflict")


class EvalDataError(RuntimeError):
    """Recorded 2B outputs are missing or malformed."""


def _pair_statement(text: str, category: str) -> dict[str, Any]:
    found = explicit_memories(text)
    if found and found[0].category == category:
        item = found[0]
        return {
            "category": category,
            "value": human_value(category, item.value),
            "canonical": canonical_phrase(category, item.value) or text,
            "polarity": polarity(category, item.value),
            "quote": text,
        }
    return {
        "category": category,
        "value": text,
        "canonical": canonicalize_text(text),
        "polarity": "",
        "quote": text,
    }


def relation_payload(pair: dict[str, Any]) -> dict[str, Any]:
    return {
        "new_statement": _pair_statement(pair["text_b"], pair["category"]),
        "existing": [{
            "id": "existing",
            **_pair_statement(pair["text_a"], pair["category"]),
        }],
    }


def _load_records(path: Path, kind: str) -> dict[str, Any]:
    if not path.exists():
        raise EvalDataError(
            f"{path} is missing; run this eval with --live --record first",
        )
    payload = json.loads(path.read_text(encoding="utf-8"))
    results = payload.get("results")
    if not isinstance(results, dict):
        raise EvalDataError(f"{path} has no results mapping")
    if payload.get("kind") not in (None, kind):
        raise EvalDataError(f"{path} is not a {kind} recording")
    return payload


def _write_records(path: Path, *, kind: str, model: str, results: dict[str, Any],
                   prompt_version: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "kind": kind,
        "model": model,
        "prompt_version": prompt_version,
        "results": results,
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


async def _run_live(
    llm: Any,
    jobs: list[tuple[str, Any]],
    *,
    runner: Any,
    concurrency: int,
) -> dict[str, Any]:
    semaphore = asyncio.Semaphore(max(1, concurrency))
    results: dict[str, Any] = {}

    async def one(key: str, payload: Any) -> tuple[str, dict[str, Any]]:
        async with semaphore:
            result = await runner(llm, payload)
        return key, {"raw": result.raw, "error": result.error}

    gathered = await asyncio.gather(*(one(key, payload) for key, payload in jobs))
    for key, value in gathered:
        results[key] = value
    return results


async def run_relation_calls(llm: Any, pairs: list[dict[str, Any]],
                             concurrency: int) -> dict[str, Any]:
    on_topic = [pair for pair in pairs if pair["label"] != "unrelated"]
    jobs = [
        (pair["id"], relation_payload(pair))
        for pair in on_topic
    ]
    return await _run_live(
        llm, jobs, runner=request_relation_json, concurrency=concurrency,
    )


async def run_parse_calls(llm: Any, statements: list[dict[str, Any]],
                          concurrency: int) -> dict[str, Any]:
    jobs = [
        (row["id"], {"text": row["text"], "clauses": split_clauses(row["text"])})
        for row in statements
    ]

    async def parser_call(client: Any, payload: dict[str, Any]) -> Any:
        return await request_parse_json(client, payload["text"], payload["clauses"])

    return await _run_live(
        llm, jobs, runner=parser_call, concurrency=concurrency,
    )


def _relation_correct(expected: str, predicted: str) -> bool:
    return expected == predicted


def evaluate_relations(
    pairs: list[dict[str, Any]],
    records: dict[str, Any],
) -> dict[str, Any]:
    on_topic = [pair for pair in pairs if pair["label"] != "unrelated"]
    rows: list[dict[str, Any]] = []
    for pair in on_topic:
        record = records.get(pair["id"]) or {}
        raw = record.get("raw") if not record.get("error") else None
        mapping = validate_relation_response(raw, ["existing"]) if raw is not None else None
        predicted = mapping["existing"] if mapping else "invalid"
        rows.append({
            "id": pair["id"],
            "label": pair["label"],
            "category": pair["category"],
            "predicted": predicted,
            "raw": raw,
            "error": record.get("error"),
        })

    def summarize(subset: list[dict[str, Any]]) -> dict[str, Any]:
        confusion = {
            expected: Counter(
                row["predicted"] for row in subset if row["label"] == expected
            )
            for expected in RELATION_LABELS
        }
        per_class = {
            label: (
                confusion[label].get(label, 0) / sum(confusion[label].values())
                if sum(confusion[label].values()) else 0.0
            )
            for label in RELATION_LABELS
        }
        correct = sum(
            1 for row in subset
            if _relation_correct(row["label"], row["predicted"])
        )
        conflict_to_compatible = sum(
            1 for row in subset
            if row["label"] == "conflict" and row["predicted"] == "compatible"
        )
        return {
            "total": len(subset),
            "correct": correct,
            "accuracy": correct / len(subset) if subset else 0.0,
            "per_class": per_class,
            "confusion": confusion,
            "conflict_to_compatible": conflict_to_compatible,
        }

    overall = summarize(rows)
    multi = summarize([
        row for row in rows if row["category"] in MULTI_VALUED_CATEGORIES
    ])
    gate = (
        overall["accuracy"] >= 0.85
        and overall["conflict_to_compatible"] <= 1
    )
    return {
        "rows": rows,
        "overall": overall,
        "multi_valued": multi,
        "gate_passed": gate,
    }


def _format_result(result: tuple[str, str, str] | None) -> str:
    if result is None:
        return "null"
    category, key, pol = result
    return f"{category}:{key}({pol})"


def evaluate_parse(
    statements: list[dict[str, Any]],
    records: dict[str, Any],
) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for statement in statements:
        text = statement["text"]
        clauses = split_clauses(text)
        record = records.get(statement["id"]) or {}
        raw = record.get("raw") if not record.get("error") else None
        parsed = (
            validate_parse_response(raw, text, clauses)
            if raw is not None else []
        )
        model_result = actual_canonical(parsed[0]) if parsed else None
        rule_found = explicit_memories(text)
        rule_result = actual_canonical(rule_found[0]) if rule_found else None
        expected = expected_canonical(statement.get("expected"))
        prefilter = parse_prefilter(text)
        trigger = bool(parse_trigger_clauses(text, rule_found))
        verdict = ""
        if rule_result == expected and model_result == expected:
            verdict = "agree"
        elif rule_result != expected:
            verdict = "rule_gap"
            if model_result != expected:
                verdict += " (model_error)"
            else:
                verdict += " (model_correct)"
        elif model_result != expected:
            verdict = "model_error"
        rows.append({
            "id": statement["id"],
            "group": statement["group"],
            "text": text,
            "rule": rule_result,
            "model": model_result,
            "expected": expected,
            "verdict": verdict,
            "prefilter": prefilter,
            "trigger": trigger,
            "error": record.get("error"),
        })

    b_rows = [row for row in rows if row["group"] == "paraphrase"]
    c_rows = [row for row in rows if row["group"] == "non_personal"]
    d_rows = [row for row in rows if row["group"] == "d"]
    b_correct = sum(
        1 for row in b_rows
        if row["expected"] is not None and row["model"] == row["expected"]
    )
    b_accuracy = b_correct / len(b_rows) if b_rows else 0.0
    c_fp = sum(
        1 for row in c_rows
        if row["expected"] is None and row["model"] is not None
    )
    d_fp = sum(
        1 for row in d_rows
        if row["expected"] is None and row["model"] is not None
    )
    d_positive = [row for row in d_rows if row["expected"] is not None]
    d_positive_correct = sum(
        1 for row in d_positive if row["model"] == row["expected"]
    )
    prefilter_b = sum(1 for row in b_rows if row["prefilter"])
    prefilter_c = sum(1 for row in c_rows if row["prefilter"])
    prefilter_d = sum(1 for row in d_rows if row["prefilter"])
    trigger_b = sum(1 for row in b_rows if row["trigger"])
    trigger_c = sum(1 for row in c_rows if row["trigger"])
    trigger_d = sum(1 for row in d_rows if row["trigger"])
    gate = (
        b_accuracy >= 0.90
        and c_fp <= 1
        and d_fp <= 2
        and prefilter_b == len(b_rows)
    )
    return {
        "rows": rows,
        "b_correct": b_correct,
        "b_total": len(b_rows),
        "b_accuracy": b_accuracy,
        "c_false_positives": c_fp,
        "c_total": len(c_rows),
        "d_false_positives": d_fp,
        "d_total": len(d_rows),
        "d_negative_total": len(d_rows) - len(d_positive),
        "d_positive_correct": d_positive_correct,
        "d_positive_total": len(d_positive),
        "prefilter": {
            "b": (prefilter_b, len(b_rows)),
            "c": (prefilter_c, len(c_rows)),
            "d": (prefilter_d, len(d_rows)),
        },
        "trigger": {
            "b": (trigger_b, len(b_rows)),
            "c": (trigger_c, len(c_rows)),
            "d": (trigger_d, len(d_rows)),
        },
        "gate_passed": gate,
        "disagreements": [
            row for row in rows if row["verdict"] != "agree"
        ],
    }


def render_relation_report(report: dict[str, Any], model_name: str) -> str:
    lines = [
        f"Memory relation eval - model={model_name} on-topic=36",
        "",
    ]
    for title, summary in (
        ("Overall (36 on-topic pairs)", report["overall"]),
        ("Multi-valued pairs (classifier is used here)", report["multi_valued"]),
    ):
        lines.extend([
            f"{title}:",
            f"  accuracy={summary['accuracy']:.1%} "
            f"({summary['correct']}/{summary['total']})",
            "  per-class accuracy: " + ", ".join(
                f"{label}={summary['per_class'][label]:.1%}"
                for label in RELATION_LABELS
            ),
            "  confusion matrix (rows=expected, cols=predicted):",
            "    expected\\pred  same  compatible  conflict  invalid",
        ])
        for label in RELATION_LABELS:
            c = summary["confusion"][label]
            lines.append(
                f"    {label:<13} {c.get('same', 0):>4} "
                f"{c.get('compatible', 0):>11} "
                f"{c.get('conflict', 0):>9} {c.get('invalid', 0):>7}"
            )
        lines.append(
            f"  conflict -> compatible errors: {summary['conflict_to_compatible']}"
        )
        lines.append("")
    lines.append(
        "Relation gate: "
        f"{'PASS' if report['gate_passed'] else 'FAIL'} "
        "(overall >= 85%, conflict->compatible <= 1)"
    )
    return "\n".join(lines)


def render_parse_report(report: dict[str, Any], model_name: str) -> str:
    lines = [
        f"Memory parse eval - model={model_name}",
        f"  b paraphrase exact-match: "
        f"{report['b_correct']}/{report['b_total']} = {report['b_accuracy']:.1%} "
        "(gate >= 90%)",
        f"  c non-personal false positives: {report['c_false_positives']} "
        f"/ {report['c_total']} (gate <= 1)",
        f"  d adversarial false positives: {report['d_false_positives']} "
        f"/ {report['d_negative_total']} negative rows "
        f"(total d={report['d_total']}, gate <= 2)",
        f"  d positive controls exact-match: "
        f"{report['d_positive_correct']}/{report['d_positive_total']}",
        f"  pre-filter pass rate: b={report['prefilter']['b'][0]}/"
        f"{report['prefilter']['b'][1]}, c={report['prefilter']['c'][0]}/"
        f"{report['prefilter']['c'][1]}, d={report['prefilter']['d'][0]}/"
        f"{report['prefilter']['d'][1]}",
        f"  parse trigger (rules missed + prefilter): b={report['trigger']['b'][0]}/"
        f"{report['trigger']['b'][1]}, c={report['trigger']['c'][0]}/"
        f"{report['trigger']['c'][1]}, d={report['trigger']['d'][0]}/"
        f"{report['trigger']['d'][1]}",
        "",
        "Parse gate: "
        f"{'PASS' if report['gate_passed'] else 'FAIL'} "
        "(b >= 90%, c FP <= 1, d FP <= 2, prefilter b = 20/20)",
        "",
        "All-statement disagreement report (rule | model | expected):",
        "  id   group       rule                              model                             expected                          verdict",
    ]
    for row in report["rows"]:
        lines.append(
            f"  {row['id']:<4} {row['group']:<11} "
            f"{_format_result(row['rule']):<33} "
            f"{_format_result(row['model']):<33} "
            f"{_format_result(row['expected']):<33} "
            f"{row['verdict']}"
        )
    disagreements = report["disagreements"]
    lines.extend([
        "",
        f"Disagreements: {len(disagreements)}",
    ])
    for row in disagreements:
        lines.append(
            f"  {row['id']} [{row['verdict']}] {row['text']} "
            f"rule={_format_result(row['rule'])} "
            f"model={_format_result(row['model'])} "
            f"expected={_format_result(row['expected'])}"
        )
    return "\n".join(lines)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Call the chat model")
    parser.add_argument("--record", action="store_true",
                        help="Write recorded outputs (implies live)")
    parser.add_argument("--relation-only", action="store_true")
    parser.add_argument("--parse-only", action="store_true")
    parser.add_argument("--relations", type=Path, default=DEFAULT_RELATIONS)
    parser.add_argument("--parse-file", type=Path, default=DEFAULT_PARSE)
    parser.add_argument("--concurrency", type=int, default=3)
    return parser.parse_args(argv)


async def run(args: argparse.Namespace) -> int:
    pairs = load_pairs(DEFAULT_PAIRS)
    statements = json.loads(DEFAULT_STATEMENTS.read_text(encoding="utf-8"))
    do_relation = not args.parse_only
    do_parse = not args.relation_only
    live = args.live or args.record
    llm: Any = None
    model_name = "recorded"
    if live:
        from src.llm import LLM

        llm = LLM(model_name="qwen-fast")
        model_name = str(getattr(getattr(llm, "cfg", None), "model", "unknown"))
    try:
        relation_records = None
        parse_records = None
        if do_relation:
            if live:
                relation_records = await run_relation_calls(
                    llm, pairs, args.concurrency,
                )
                if args.record:
                    _write_records(
                        args.relations, kind="relation", model=model_name,
                        results=relation_records,
                        prompt_version=RELATION_PROMPT_VERSION,
                    )
            else:
                payload = _load_records(args.relations, "relation")
                relation_records = payload["results"]
                model_name = str(payload.get("model") or model_name)
        if do_parse:
            if live:
                parse_records = await run_parse_calls(
                    llm, statements, args.concurrency,
                )
                if args.record:
                    _write_records(
                        args.parse_file, kind="parse", model=model_name,
                        results=parse_records,
                        prompt_version=PARSE_PROMPT_VERSION,
                    )
            else:
                payload = _load_records(args.parse_file, "parse")
                parse_records = payload["results"]
                model_name = str(payload.get("model") or model_name)
    except EvalDataError as exc:
        print(f"[error] {exc}", file=sys.stderr)
        return 2
    gates: list[bool] = []
    if do_relation and relation_records is not None:
        relation_report = evaluate_relations(pairs, relation_records)
        print(render_relation_report(relation_report, model_name))
        gates.append(relation_report["gate_passed"])
        print()
    if do_parse and parse_records is not None:
        parse_report = evaluate_parse(statements, parse_records)
        print(render_parse_report(parse_report, model_name))
        gates.append(parse_report["gate_passed"])
        print()
    if do_relation and relation_records is not None:
        print(
            "Suggested default llm_relation="
            + ("true" if relation_report["gate_passed"] else "false")
        )
    if do_parse and parse_records is not None:
        print(
            "Suggested default llm_parse="
            + ("true" if parse_report["gate_passed"] else "false")
        )
    return 0 if all(gates) else 1


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(run(parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(main())
