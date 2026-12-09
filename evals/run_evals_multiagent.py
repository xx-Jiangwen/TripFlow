#!/usr/bin/env python
"""新路线（Multi-Agent：需求澄清 + 多城市规划）离线评估入口。

与 ``evals/run_evals.py`` **分开**运行，而不是合并场景目录：

- 旧集（`evals/scenarios/`）衡量机酒比价链路，其通过率是**旧流程的基线**；
- 新集（`evals/scenarios_multiagent/`）衡量需求澄清与多城市规划。

两者的场景不在考同一件事，合并只会让"通过率 50%"这种数字失去含义。
新路线 §M0 明确要求"现有 eval 基线代表旧流程，不与新目标直接混用"。

用法::

    .venv/bin/python -m evals.run_evals_multiagent
    .venv/bin/python -m evals.run_evals_multiagent --json out.json

退出码：全部场景通过为 0，否则为 1。
**注意**：新集当前含**刻意声明的基线失败项**（尚未实现的澄清能力），
因此在 M1 落地前退出码预期为 1。这不是回归，是差距清单。
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evals.harness.report import render_report, summarize, write_report  # noqa: E402
from evals.harness.runner import run_all, write_results  # noqa: E402
from evals.harness.scenarios import load_all_multiagent  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="TripFlow 新路线离线评估")
    parser.add_argument("--json", type=Path, default=Path("evals/results/multiagent.json"))
    parser.add_argument("--report", type=Path, default=Path("evals/results/multiagent.md"))
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()

    scenarios = load_all_multiagent()
    results = asyncio.run(run_all(scenarios))

    write_results(results, args.json)
    payload = json.loads(args.json.read_text(encoding="utf-8"))
    payload["summary"] = summarize(results)
    args.json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    if args.report:
        write_report(results, args.report)
    if not args.quiet:
        print(render_report(results))

    passed = sum(1 for r in results if r.ok)
    print(f"\n新路线场景：{passed}/{len(results)} 通过")
    print(f"结果已写入: {args.json}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
