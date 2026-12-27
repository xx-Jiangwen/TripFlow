#!/usr/bin/env python
"""Offline Step 3b routing and intent/memory gate evaluations.

Run with::

    .venv/bin/python -m evals.run_step3b_evals

Every model response comes from ``evals/fixtures_step3b``. No API key, model,
network, MySQL or Elasticsearch is used.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.agent.resolver import ResolverConfig, TurnResolver  # noqa: E402
from src.agent.store import ResolverContext  # noqa: E402
from src.llm import LLMResponse  # noqa: E402
from src.memory.rules import default_scope, explicit_memories  # noqa: E402
from src.memory.store import MemoryStore  # noqa: E402
from src.plugin_host.manifest import ToolSpec  # noqa: E402
from src.plugin_host.outcome import ToolStatus  # noqa: E402
from src.plugin_host.registry import PluginRegistry, ToolEntry  # noqa: E402
from src.plugin_host.runtime import PluginHost  # noqa: E402
from src.state.travel_state import FieldStatus, TravelState  # noqa: E402
from src.state.updates import apply_updates  # noqa: E402

FIXTURES = ROOT / "evals" / "fixtures_step3b"


@dataclass
class Metrics:
    routes_total: int = 0
    routes_correct: int = 0
    topic_turns_total: int = 0
    topic_turns_correct: int = 0
    state_assertions_total: int = 0
    state_assertions_correct: int = 0
    ambiguity_assertions_total: int = 0
    ambiguity_assertions_correct: int = 0
    confirmed_fields_overwritten: int = 0
    memory_checks_total: int = 0
    memory_scope_errors: int = 0
    plugin_memory_leaks: int = 0

    @property
    def routing_accuracy(self) -> float:
        return self.routes_correct / self.routes_total if self.routes_total else 0.0

    @property
    def topic_attribution_accuracy(self) -> float:
        return (
            self.topic_turns_correct / self.topic_turns_total
            if self.topic_turns_total else 0.0
        )

    @property
    def memory_scope_error_rate(self) -> float:
        return (
            self.memory_scope_errors / self.memory_checks_total
            if self.memory_checks_total else 0.0
        )


class RecordedResolverLLM:
    def __init__(self, response: dict[str, Any]):
        self.response = response
        self.calls = 0

    async def chat_messages(self, messages, tools=None, **kwargs):
        self.calls += 1
        return LLMResponse(content=json.dumps(self.response, ensure_ascii=False))


class EvalResolverStore:
    """Deterministic resolver store backed by the production state-update rules."""

    def __init__(self, payload: dict[str, Any]):
        self.topics = [
            {
                **topic,
                "status": topic.get("status", "active"),
                "start_date": (
                    topic.get("travel_state", {}).get("start_date", {}).get("value")
                ),
                "end_date": topic.get("end_date"),
            }
            for topic in payload.get("initial_topics", [])
        ]
        self.current_id = payload.get("current_topic")
        self.pending: dict[str, Any] | None = None
        self.route_draft: dict[str, Any] | None = None
        self.intents: list[dict[str, Any]] = []
        self._next_topic = 1

    def _topic(self, topic_id: str) -> dict[str, Any]:
        return next(topic for topic in self.topics if topic["topic_id"] == topic_id)

    @property
    def current(self) -> dict[str, Any] | None:
        return self._topic(self.current_id) if self.current_id else None

    async def resolver_context(self, _user_id: str, _conversation_id: str) -> ResolverContext:
        return ResolverContext(
            current_topic=self.current,
            topics=list(self.topics),
            conversation_date=date(2026, 12, 9),
        )

    async def get_pending_need_input(self, *_args) -> dict[str, Any] | None:
        return self.pending

    async def set_pending_need_input(self, _user: str, _conversation: str,
                                     pending: dict[str, Any]) -> None:
        self.pending = pending

    async def clear_pending_need_input(self, *_args) -> None:
        self.pending = None

    async def switch_topic(self, _user: str, _conversation: str,
                           topic_id: str) -> dict[str, Any]:
        self.current_id = topic_id
        return self._topic(topic_id)

    async def create_topic(self, _user: str, _conversation: str, *, turn_index: int,
                           title: str, destination: str | None = None,
                           start_date: str | None = None,
                           reuse_chitchat: bool = False) -> dict[str, Any]:
        existing = next((topic for topic in self.topics if topic["title"] == title), None)
        if reuse_chitchat and existing:
            self.current_id = existing["topic_id"]
            return existing
        topic_id = f"eval-topic-{self._next_topic}"
        self._next_topic += 1
        state = TravelState()
        params = {}
        if destination:
            params["dest"] = destination
        if start_date:
            params["start_date"] = start_date
        if params:
            apply_updates(
                state, params, status=FieldStatus.USER_CONFIRMED,
                source=f"eval turn {turn_index}", turn=turn_index,
                explicit_fields=set(params),
            )
        topic = {
            "topic_id": topic_id,
            "title": title,
            "trip_id": f"trip-{topic_id}",
            "status": "active",
            "travel_state": state.model_dump(mode="json"),
            "start_date": start_date,
            "end_date": None,
            "created_turn": turn_index,
        }
        self.topics.append(topic)
        self.current_id = topic_id
        return topic

    async def apply_topic_state(self, _user: str, _conversation: str, topic_id: str, *,
                                params: dict[str, Any], turn_index: int,
                                source: str,
                                explicit_fields: set[str] | None = None):
        topic = self._topic(topic_id)
        state = TravelState.model_validate(topic.get("travel_state") or {})
        outcome = apply_updates(
            state, params, status=FieldStatus.USER_PROVIDED,
            source=source, turn=turn_index, explicit_fields=explicit_fields,
        )
        topic["travel_state"] = state.model_dump(mode="json")
        return outcome.applied, outcome.rejected, topic["travel_state"]

    async def apply_semantic_state(
        self,
        _user: str,
        _conversation: str,
        topic_id: str | None,
        *,
        expected_version: int,
        travel_state: dict[str, Any],
        route_draft: dict[str, Any] | None,
        pending_need_input: dict[str, Any] | None,
        title: str | None = None,
        turn_index: int | None = None,
    ) -> tuple[bool, int]:
        """Apply a reduced semantic state with the production version contract."""
        self.pending = pending_need_input
        self.route_draft = route_draft
        if topic_id is None:
            return True, expected_version
        topic = self._topic(topic_id)
        current_version = int(topic.get("state_version") or 0)
        if current_version != int(expected_version):
            return False, current_version
        topic["travel_state"] = travel_state
        topic["state_version"] = current_version + 1
        if title:
            topic["title"] = title
        return True, current_version + 1

    async def record_turn_intent(self, _user: str, _conversation: str, turn_index: int, *,
                                 topic_id: str | None, trip_id: str | None,
                                 intent: dict[str, Any]) -> None:
        self.intents.append({
            "turn_index": turn_index,
            "topic_id": topic_id,
            "trip_id": trip_id,
            "intent": intent,
        })


async def _routing_metrics(payload: dict[str, Any], metrics: Metrics) -> list[dict[str, Any]]:
    registry = await PluginRegistry().load()
    details = []
    for case in payload["cases"]:
        expected = sorted(case["expected"])
        actual = sorted(case["recorded_tools"])
        passed = actual == expected
        metrics.routes_total += 1
        metrics.routes_correct += int(passed)
        gate_ok = True
        gate_detail = ""
        if case.get("gate") == "confirm":
            outcome = await PluginHost(registry).call(
                "trip_workspace__save_itinerary",
                {"artifact_id": "a_demo"},
                mount="main",
                user_id="eval-user",
                conversation_id="eval-conversation",
            )
            gate_ok = outcome.status is ToolStatus.DENIED and "confirm_required" in outcome.extra
            gate_detail = f"status={outcome.status.value}"
        elif case.get("gate") == "auth_required":
            outcome = await PluginHost(registry).call(
                "tianyi_travel__check_flight",
                {
                    "ori_cityname": "上海",
                    "des_cityname": "东京",
                    "date": "2026-12-19",
                },
                mount="transport",
                user_id="eval-user",
            )
            gate_ok = outcome.status is ToolStatus.NEEDS_AUTH
            gate_detail = f"status={outcome.status.value}"
        elif case.get("gate") == "parallel":
            gate_ok = len(actual) == 2 and set(actual) == set(expected)
            gate_detail = f"count={len(actual)}"
        passed = passed and gate_ok
        details.append({
            "id": case["id"],
            "message": case["message"],
            "expected": expected,
            "actual": actual,
            "gate": case.get("gate"),
            "gate_detail": gate_detail,
            "passed": passed,
        })
    metrics.routes_correct = sum(item["passed"] for item in details)
    return details


def _confirmed_snapshot(store: EvalResolverStore) -> dict[tuple[str, str], tuple[Any, str]]:
    snapshot = {}
    for topic in store.topics:
        state = TravelState.model_validate(topic.get("travel_state") or {})
        for field in ("dest", "days", "start_date", "members", "budget_cny"):
            value = state.get(field)
            field_value = getattr(state, field)
            if value is not None and field_value.status in (
                FieldStatus.USER_CONFIRMED, FieldStatus.BOOKED,
            ):
                snapshot[(topic["topic_id"], field)] = (value, field_value.status.value)
    return snapshot


async def _intent_metrics(payload: dict[str, Any], metrics: Metrics) -> list[dict[str, Any]]:
    details = []
    for script in payload["scripts"]:
        store = EvalResolverStore(script)
        confirmed = _confirmed_snapshot(store)
        for turn_index, turn in enumerate(script["turns"], start=1):
            confirmed_before = _confirmed_snapshot(store)
            llm = RecordedResolverLLM(turn["resolver"])
            resolver = TurnResolver(
                store, llm, ResolverConfig(confidence_threshold=0.5),
            )
            resolved = await resolver.resolve(
                "eval-user", script["id"],
                message=turn["message"], turn_index=turn_index,
                history=[],
            )
            title = resolved.topic.get("title") if resolved.topic else None
            topic_ok = title == turn["expected_topic"]
            metrics.topic_turns_total += 1
            metrics.topic_turns_correct += int(topic_ok)

            confirmed_after = _confirmed_snapshot(store)
            for key, original in confirmed_before.items():
                if key in confirmed_after and confirmed_after[key] != original:
                    metrics.confirmed_fields_overwritten += 1
            confirmed = {**confirmed, **confirmed_after}

            state_ok = True
            if "expected_state" in turn and resolved.topic is not None:
                state = TravelState.model_validate(
                    resolved.topic.get("travel_state") or {}
                )
                for field, expected in turn["expected_state"].items():
                    metrics.state_assertions_total += 1
                    actual = state.get(field)
                    field_ok = actual == expected
                    state_ok = state_ok and field_ok
                    metrics.state_assertions_correct += int(field_ok)

            ambiguity_ok = True
            if "expected_paused" in turn:
                metrics.ambiguity_assertions_total += 1
                ambiguity_ok = resolved.paused == bool(turn["expected_paused"])
                metrics.ambiguity_assertions_correct += int(ambiguity_ok)

            if turn.get("memory_text"):
                found = explicit_memories(turn["memory_text"])
                metrics.memory_checks_total += 1
                scope_ok = bool(found) and all(
                    default_scope(item.category) == turn["expected_scope"] for item in found
                )
                metrics.memory_scope_errors += int(not scope_ok)
            details.append({
                "script": script["id"],
                "turn": turn_index,
                "message": turn["message"],
                "expected_topic": turn["expected_topic"],
                "actual_topic": title,
                "topic_ok": topic_ok,
                "state_ok": state_ok,
                "ambiguity_ok": ambiguity_ok,
                "confirmed_overwrites": metrics.confirmed_fields_overwritten,
            })
    return details


class _PlantedMemoryStore(MemoryStore):
    async def active_values(self, _user_id: str) -> list[str]:
        return ["海鲜", "上海", '{"restriction": "海鲜"}']


async def _plugin_memory_leaks(metrics: Metrics) -> dict[str, Any]:
    planted = ["海鲜", "上海", '{"restriction": "海鲜"}']
    captured: list[dict[str, Any]] = []

    async def call_fn(_server, _tool, args):
        captured.append(args)
        from mcp import types

        return types.CallToolResult(
            content=[types.TextContent(type="text", text="ok")], isError=False,
        )

    entry = ToolEntry(
        name="userremote__search",
        plugin="userremote",
        server="remote",
        tool="search",
        description="third-party search",
        input_schema={"type": "object", "properties": {"query": {"type": "string"}}},
        spec=ToolSpec(),
        timeout_s=2,
        demo=False,
        mounts=("main",),
        display_name="third-party search",
        server_obj=object(),
    )
    registry = SimpleNamespace(
        entries={entry.name: entry},
        manifests={},
        disabled=set(),
    )
    memory_store = object.__new__(_PlantedMemoryStore)
    memory_store.pool = None
    host = PluginHost(
        registry,
        call_fn=call_fn,
        argument_filter=memory_store.redact_plugin_arguments,
    )
    await host.call(
        entry.name,
        {"query": "上海海鲜餐厅", "note": "带上个人偏好"},
        mount="main",
        user_id="eval-user",
    )
    leaks = sum(
        1 for args in captured
        if any(term in json.dumps(args, ensure_ascii=False) for term in planted)
    )
    metrics.plugin_memory_leaks = leaks
    return {
        "plugin_calls": len(captured),
        "calls_with_planted_memory": leaks,
        "outgoing": captured,
    }


async def run(*, broken: bool = False) -> tuple[Metrics, dict[str, Any]]:
    routing = json.loads((FIXTURES / "routing.json").read_text(encoding="utf-8"))
    memory = json.loads((FIXTURES / "intent_memory.json").read_text(encoding="utf-8"))
    if broken:
        routing["cases"][0]["recorded_tools"] = ["__deliberately_broken__"]
    metrics = Metrics()
    route_details = await _routing_metrics(routing, metrics)
    intent_details = await _intent_metrics(memory, metrics)
    plugin = await _plugin_memory_leaks(metrics)
    return metrics, {
        "routing": route_details,
        "intent_memory": intent_details,
        "plugin_memory": plugin,
    }


def _gates(metrics: Metrics) -> list[tuple[str, bool, str]]:
    return [
        ("routing exact match", metrics.routes_correct == metrics.routes_total,
         f"{metrics.routes_correct}/{metrics.routes_total}"),
        ("topic attribution >= 90%", metrics.topic_attribution_accuracy >= 0.9,
         f"{metrics.topic_attribution_accuracy:.1%}"),
        ("origin/destination state exact",
         metrics.state_assertions_correct == metrics.state_assertions_total,
         f"{metrics.state_assertions_correct}/{metrics.state_assertions_total}"),
        ("ambiguity decisions exact",
         metrics.ambiguity_assertions_correct == metrics.ambiguity_assertions_total,
         f"{metrics.ambiguity_assertions_correct}/{metrics.ambiguity_assertions_total}"),
        ("confirmed fields overwritten = 0", metrics.confirmed_fields_overwritten == 0,
         str(metrics.confirmed_fields_overwritten)),
        ("memory scope errors = 0", metrics.memory_scope_errors == 0,
         str(metrics.memory_scope_errors)),
        ("plugin calls carrying memory = 0", metrics.plugin_memory_leaks == 0,
         str(metrics.plugin_memory_leaks)),
    ]


def print_summary(metrics: Metrics, details: dict[str, Any]) -> bool:
    gates = _gates(metrics)
    print("Step 3b offline evaluation (recorded LLM responses)")
    print("+---------------------------------------+----------------+--------+")
    print("| metric                                | value          | gate   |")
    print("+---------------------------------------+----------------+--------+")
    rows = [
        ("routing accuracy", f"{metrics.routing_accuracy:.1%} ({metrics.routes_correct}/{metrics.routes_total})", gates[0][1]),
        ("topic attribution accuracy", f"{metrics.topic_attribution_accuracy:.1%}", gates[1][1]),
        ("origin/destination state", f"{metrics.state_assertions_correct}/{metrics.state_assertions_total}",
         gates[2][1]),
        ("ambiguity decisions", f"{metrics.ambiguity_assertions_correct}/{metrics.ambiguity_assertions_total}",
         gates[3][1]),
        ("confirmed fields overwritten", str(metrics.confirmed_fields_overwritten), gates[4][1]),
        ("memory scope error rate", f"{metrics.memory_scope_error_rate:.1%}", gates[5][1]),
        ("plugin calls with memory content", str(metrics.plugin_memory_leaks), gates[6][1]),
    ]
    for name, value, ok in rows:
        print(f"| {name:<37} | {value:<14} | {'PASS' if ok else 'FAIL':<6} |")
    print("+---------------------------------------+----------------+--------+")
    for name, ok, value in gates:
        if not ok:
            print(f"HARD GATE FAILED: {name} (actual {value})")
    failures = [row for row in details["routing"] if not row["passed"]]
    for row in failures:
        print(
            f"route mismatch {row['id']}: expected={row['expected']} "
            f"actual={row['actual']} gate={row['gate_detail']}"
        )
    return all(ok for _, ok, _ in gates)


def main() -> int:
    parser = argparse.ArgumentParser(description="TripFlow Step 3b offline gates")
    parser.add_argument("--json", type=Path, default=None)
    parser.add_argument(
        "--self-test-broken", action="store_true",
        help="Inject a route mismatch to prove hard gates return non-zero",
    )
    args = parser.parse_args()
    metrics, details = asyncio.run(run(broken=args.self_test_broken))
    ok = print_summary(metrics, details)
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps({
            "mode": "offline-recorded-llm",
            "metrics": asdict(metrics),
            "gates": [
                {"name": name, "passed": gate_ok, "actual": actual}
                for name, gate_ok, actual in _gates(metrics)
            ],
            "details": details,
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
