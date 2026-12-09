"""并行检索的延迟对照实验（Agent 2 验收标准 5）。

验收标准要求"离线评估中记录到并行带来的延迟变化"。评估 fixture 的分支
都太快（<0.4s），单看默认基线**看不出并行收益**——这不是缺陷，而是
数据源太快的必然结果。因此这里注入固定延迟，模拟接了真实外部 API 的
情况，做并行/串行对照，把收益量化出来。

用法：
    .venv/bin/python -I evals/bench_parallel.py          # 打印对照结果
    .venv/bin/python -I evals/bench_parallel.py --check   # 断言加速比达标

退出码非 0 表示并行失效（例如有人误把分支改回串行，或把并发上限调到 1）。
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path

# 支持 -I（隔离模式）运行：此时脚本目录与 cwd 都不在 sys.path 上。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import src.orchestrator as orch  # noqa: E402
from evals.harness.runner import run_scenario  # noqa: E402
from evals.harness.scenarios import SCENARIO_DIR, load_scenario  # noqa: E402

DELAY = 0.5          # 每个检索分支的模拟延迟
MIN_SPEEDUP = 2.5    # 四个分支理论上限接近 4×，留出调度开销余量


async def _slow_async(*a, **k):
    await asyncio.sleep(DELAY)
    return []


def _slow_sync(*a, **k):
    time.sleep(DELAY)
    return []


async def measure(limit: int):
    """在给定并发上限下跑一次，返回 (墙钟, 分支耗时和, 是否重叠)。"""
    from src import config_limits

    config_limits.MAX_PARALLEL_RETRIEVALS = limit
    orch._SEMAPHORES.clear()   # 上限变了，信号量需重建
    for name in ("search_flights", "search_hotels", "search_attractions"):
        setattr(orch, name, _slow_async)
    orch.retrieve_guides = _slow_sync

    scen = load_scenario(SCENARIO_DIR / "unbooked-chengdu-4d.yaml")
    r = await run_scenario(scen)
    assert r.error is None, r.error
    return r.retrieval_wall_s, r.retrieval_serial_sum_s, r.retrieval_overlap


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="断言加速比达标")
    args = parser.parse_args()

    par_wall, serial_sum, overlap = await measure(limit=4)
    ser_wall, _, no_overlap = await measure(limit=1)
    speedup = ser_wall / par_wall if par_wall else 0.0

    print(f"分支数=4  每个分支模拟延迟={DELAY}s")
    print(f"并行(上限4): 阶段墙钟={par_wall:.2f}s  分支耗时和={serial_sum:.2f}s  重叠={overlap}")
    print(f"串行(上限1): 阶段墙钟={ser_wall:.2f}s  重叠={no_overlap}")
    print(f"加速比={speedup:.2f}×")

    if not args.check:
        return 0

    ok = True
    if not overlap:
        print("❌ 并行模式下未观测到分支窗口重叠——检索实际是串行的")
        ok = False
    if no_overlap:
        print("❌ 串行模式(上限1)出现了窗口重叠——并发闸门失效")
        ok = False
    if speedup < MIN_SPEEDUP:
        print(f"❌ 加速比 {speedup:.2f}× 低于阈值 {MIN_SPEEDUP}×")
        ok = False
    if ok:
        print(f"✅ 通过：加速比 {speedup:.2f}× ≥ {MIN_SPEEDUP}×")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
