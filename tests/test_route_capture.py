from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.capture_route import (
    build_route_draft,
    capture_route_queries,
    parse_args,
    start_date_notice,
)
from src.agent.route_tools import TIANYI_FLIGHT, TIANYI_HOTEL, TIANYI_TRAIN
from src.plugin_host.cache import ToolResultCache
from src.plugin_host.manifest import load_manifest
from src.plugin_host.outcome import ToolOutcome, ToolStatus
from src.plugin_host.registry import PluginRegistry
from src.plugin_host.runtime import PluginHost

ROOT = Path(__file__).resolve().parents[1]
TIANYI_ROOT = ROOT / "plugins" / "builtin" / "tianyi-travel"


class _Clock:
    def __init__(self):
        self.value = 1000.0
        self.base = datetime(2026, 12, 21, 8, 0, tzinfo=timezone.utc)

    def __call__(self) -> float:
        return self.value

    def utcnow(self) -> datetime:
        return self.base + timedelta(seconds=self.value - 1000.0)

    def advance(self, seconds: float) -> None:
        self.value += seconds


class _Auth:
    def __init__(self, secret: str):
        self.secret = secret

    async def is_enabled(self, _user: str, _plugin: str) -> bool:
        return True

    async def get_credentials(self, _user: str, _plugin: str) -> dict[str, str]:
        return {"API_KEY": self.secret}


def _raw(payload: dict) -> SimpleNamespace:
    return SimpleNamespace(
        is_error=False,
        content=[SimpleNamespace(text=json.dumps(payload, ensure_ascii=False))],
    )


def _flight_payload(date: str, *, echoed: str = "") -> dict:
    suffix = f"/{echoed}" if echoed else ""
    return {
        "code": 200,
        "data": {
            "ai_flightDate": date,
            "tripList": [{
                "flightItineraryList": [{
                    "minPrice": 680,
                    "detailUrl": f"https://example.test/flight{suffix}",
                    "flightSegments": [{
                        "duration": 120,
                        "flightList": [{
                            "carrierCode": "CA",
                            "flightNo": "100",
                            "takeoffTime": f"{date} 08:00",
                            "arriveTime": f"{date} 10:00",
                        }],
                    }],
                    "priceList": [{"cabinName": "经济舱", "totalSalePrice": 680}],
                }],
            }],
        },
    }


@pytest.mark.asyncio
async def test_tianyi_capture_writes_only_safe_outcome_fields(tmp_path, monkeypatch):
    capture_dir = tmp_path / "capture"
    monkeypatch.setenv("TRIPFLOW_CAPTURE_DIR", str(capture_dir))
    registry = await PluginRegistry().load()
    secret = "credential-must-not-enter-capture"
    user_id = "private-user-must-not-enter-capture"
    received: list[dict] = []

    async def remote(_server, _tool, args):
        received.append(args)
        return _raw(_flight_payload("2027-10-01", echoed=secret))

    host = PluginHost(registry, call_fn=remote, auth_store=_Auth(secret))
    outcome = await host.call(
        "tianyi_travel__check_flight",
        {
            "ori_cityname": "成都",
            "des_cityname": "北京",
            "date": "2027-10-01",
            "orderField": "amount",
            "token": "caller-hidden-token",
            "timeout": 9,
        },
        mount="transport",
        user_id=user_id,
        refresh=True,
    )

    assert outcome.status is ToolStatus.OK
    assert received == [{
        "ori_cityname": "成都",
        "des_cityname": "北京",
        "date": "2027-10-01",
        "orderField": "amount",
    }]
    raw_capture = (capture_dir / "capture.jsonl").read_text(encoding="utf-8")
    assert secret not in raw_capture
    assert "caller-hidden-token" not in raw_capture
    assert user_id not in raw_capture
    record = json.loads(raw_capture)
    assert set(record) == {
        "tool", "args", "status", "error_code", "content", "artifact",
        "duration_ms", "captured_at",
    }
    assert record["tool"] == "tianyi_travel__check_flight"
    assert record["args"] == received[0]
    assert record["status"] == "OK"
    assert record["artifact"]["renderer"] == "markdown"
    assert isinstance(record["duration_ms"], int) and record["duration_ms"] >= 0
    assert datetime.fromisoformat(record["captured_at"]).tzinfo is not None
    assert "headers" not in record and "user_id" not in record


@pytest.mark.asyncio
async def test_capture_is_disabled_without_env_and_ignores_other_plugins(
    tmp_path, monkeypatch,
):
    capture_dir = tmp_path / "capture"
    monkeypatch.delenv("TRIPFLOW_CAPTURE_DIR", raising=False)
    registry = await PluginRegistry().load()

    async def tianyi_remote(_server, _tool, _args):
        return _raw(_flight_payload("2027-10-01"))

    host = PluginHost(registry, call_fn=tianyi_remote, auth_store=_Auth("secret"))
    await host.call(
        "tianyi_travel__check_flight",
        {"ori_cityname": "成都", "des_cityname": "北京", "date": "2027-10-01"},
        mount="transport",
        user_id="u",
    )
    assert not capture_dir.exists()

    monkeypatch.setenv("TRIPFLOW_CAPTURE_DIR", str(capture_dir))

    async def mock_remote(_server, _tool, _args):
        return _raw({
            "data": {
                "flights": [{
                    "airline": "演示航空",
                    "price_cny": 300,
                    "depart": "08:00",
                    "arrive": "09:00",
                }],
            },
        })

    mock_host = PluginHost(registry, call_fn=mock_remote)
    outcome = await mock_host.call(
        "flight_hotel_mock__search_flights",
        {"origin": "东京", "dest": "大阪", "date": "2027-10-01"},
        mount="transport",
    )
    assert outcome.status is ToolStatus.OK
    assert not (capture_dir / "capture.jsonl").exists()


@pytest.mark.asyncio
async def test_tianyi_three_route_tools_use_existing_cache_for_five_minutes(
    monkeypatch,
):
    capture_dir = ROOT / "data" / "tianyi_capture_test_should_not_exist"
    monkeypatch.delenv("TRIPFLOW_CAPTURE_DIR", raising=False)
    clock = _Clock()
    cache = ToolResultCache(max_entries=20, clock=clock, utcnow=clock.utcnow)
    registry = await PluginRegistry().load()
    calls = 0

    async def remote(_server, _tool, args):
        nonlocal calls
        calls += 1
        return _raw(_flight_payload(str(args["date"])))

    host = PluginHost(
        registry,
        call_fn=remote,
        auth_store=_Auth("secret"),
        cache=cache,
    )
    args = {
        "ori_cityname": "成都",
        "des_cityname": "北京",
        "date": "2027-10-01",
        "orderField": "amount",
    }
    first = await host.call(
        "tianyi_travel__check_flight", args, mount="transport", user_id="u",
    )
    clock.advance(120)
    cached = await host.call(
        "tianyi_travel__check_flight", args, mount="transport", user_id="u",
    )
    refreshed = await host.call(
        "tianyi_travel__check_flight", args, mount="transport", user_id="u",
        refresh=True,
    )

    assert first.status is ToolStatus.OK
    assert cached.artifact is not None
    assert cached.artifact.provenance["cached"] is True
    assert "2 分钟前取得" in cached.content
    assert refreshed.artifact is not None
    assert "cached" not in refreshed.artifact.provenance
    assert calls == 2
    assert not capture_dir.exists()


def test_tianyi_route_manifest_enables_only_five_minute_cache():
    manifest = load_manifest(TIANYI_ROOT, builtin=True)

    for name in ("check_flight", "check_hotel", "check_train"):
        spec = manifest.tool_spec(name)
        assert spec.idempotent is True
        assert spec.cache_ttl_s == 300
    assert manifest.tool_spec("check_weather").cache_ttl_s is None


class _ScriptHost:
    def __init__(self, *, fail_first: str | None = None):
        self.calls: list[tuple[str, dict, dict]] = []
        self.fail_first = fail_first

    async def tools_for_async(self, mount: str, user_id: str | None = None):
        del mount, user_id
        return [
            SimpleNamespace(name=TIANYI_FLIGHT),
            SimpleNamespace(name=TIANYI_HOTEL),
            SimpleNamespace(name=TIANYI_TRAIN),
        ]

    async def call(self, name: str, args: dict, **kwargs):
        self.calls.append((name, dict(args), dict(kwargs)))
        if self.fail_first == "quota":
            return ToolOutcome(
                ToolStatus.ERROR,
                "quota",
                error_code="quota_exceeded",
            )
        return ToolOutcome(ToolStatus.OK, "captured")


@pytest.mark.asyncio
async def test_capture_script_uses_route_plan_and_forces_live_queries():
    args = parse_args([
        "--origin", "成都",
        "--destinations", "北京", "上海", "广州",
        "--days", "10",
        "--start-date", "2027-10-01",
        "--split", "3", "3", "4",
    ])
    draft = build_route_draft(args, today=date(2026, 12, 21))
    host = _ScriptHost()

    run = await capture_route_queries(host, draft, user_id="u")

    assert args.train_samples == 3
    assert run.planned == 32
    assert run.attempted == 32
    assert run.flight_queries == 18
    assert run.hotel_queries == 11
    assert run.train_queries == 3
    assert run.blocked is None
    assert run.statuses == {"OK": 32}
    assert all(item[2]["refresh"] is True for item in host.calls)
    assert {name for name, _, _ in host.calls} == {
        TIANYI_FLIGHT, TIANYI_HOTEL, TIANYI_TRAIN,
    }
    assert host.calls[0][1] == {
        "ori_cityname": "成都",
        "des_cityname": "北京",
        "date": "2027-10-01",
        "orderField": "amount",
    }
    assert any(
        name == TIANYI_HOTEL and args["cityname"] == "广州"
        for name, args, _ in host.calls
    )
    flight_args = [
        call_args for name, call_args, _ in host.calls
        if name == TIANYI_FLIGHT
    ]
    train_args = [
        call_args for name, call_args, _ in host.calls
        if name == TIANYI_TRAIN
    ]
    assert train_args == flight_args[:3]


@pytest.mark.asyncio
async def test_capture_script_train_samples_all_records_every_flight_key():
    args = parse_args([
        "--origin", "成都",
        "--destinations", "北京", "上海", "广州",
        "--days", "10",
        "--start-date", "2027-10-01",
        "--split", "3", "3", "4",
        "--train-samples", "all",
    ])
    draft = build_route_draft(args, today=date(2026, 12, 21))
    host = _ScriptHost()

    run = await capture_route_queries(
        host,
        draft,
        user_id="u",
        train_samples=args.train_samples,
    )

    assert args.train_samples is None
    assert run.planned == 47
    assert run.train_queries == 18


@pytest.mark.asyncio
async def test_capture_script_stops_after_quota_without_more_requests():
    args = parse_args([
        "--origin", "成都",
        "--destinations", "北京",
        "--days", "2",
        "--start-date", "2027-10-01",
        "--split", "2",
    ])
    host = _ScriptHost(fail_first="quota")

    run = await capture_route_queries(
        host,
        build_route_draft(args, today=date(2026, 12, 21)),
        user_id="u",
    )

    assert run.planned == 5
    assert run.attempted == 1
    assert "额度" in (run.blocked or "")
    assert len(host.calls) == 1


def test_capture_script_rejects_past_start_date():
    args = parse_args([
        "--origin", "成都",
        "--destinations", "北京",
        "--days", "2",
        "--start-date", "2026-12-20",
        "--split", "2",
    ])

    with pytest.raises(ValueError, match="不能早于今天"):
        build_route_draft(args, today=date(2026, 12, 21))


def test_capture_script_warns_only_beyond_three_hundred_days():
    start = date(2027, 10, 1)

    assert start_date_notice(
        start, start - timedelta(days=300),
    ) is None
    notice = start_date_notice(
        start, start - timedelta(days=301),
    )
    assert notice is not None
    assert "301 天" in notice
    assert "可能超出航司预售期" in notice


def test_gitignore_ignores_dataset_symlink_and_capture_directory(tmp_path):
    for path in ("data/xhs_travel_dataset", "data/tianyi_capture/capture.jsonl"):
        result = subprocess.run(
            ["git", "check-ignore", "-q", path],
            cwd=ROOT,
            check=False,
        )
        assert result.returncode == 0, path


def test_link_dataset_creates_once_and_skips_existing_link(tmp_path):
    worktree = tmp_path / "worktree"
    source = tmp_path / "main-checkout" / "data" / "xhs_travel_dataset"
    (worktree / "scripts").mkdir(parents=True)
    source.mkdir(parents=True)
    (source / "posts.csv").write_text("id\n", encoding="utf-8")
    copied = worktree / "scripts" / "link_dataset.sh"
    shutil.copy2(ROOT / "scripts" / "link_dataset.sh", copied)
    env = {
        **os.environ,
        "TRIPFLOW_XHS_DATASET_SOURCE": str(source),
    }

    first = subprocess.run(
        ["bash", str(copied)],
        cwd=worktree,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    second = subprocess.run(
        ["bash", str(copied)],
        cwd=worktree,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )

    target = worktree / "data" / "xhs_travel_dataset"
    assert first.returncode == 0, first.stderr
    assert target.is_symlink()
    assert target.resolve() == source.resolve()
    assert second.returncode == 0, second.stderr
    assert "已存在" in second.stdout
    assert target.resolve() == source.resolve()
