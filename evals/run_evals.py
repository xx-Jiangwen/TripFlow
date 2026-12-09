#!/usr/bin/env python
"""离线评估入口。

用法::

    python -m evals.run_evals                  # 跑全部场景，打印报告
    python -m evals.run_evals --json out.json  # 同时写结构化结果
    python -m evals.run_evals --report r.md    # 写 Markdown 报告
    python -m evals.run_evals --baseline b.json # 与基线对比

退出码：全部场景通过为 0，否则为 1（便于 CI 卡住回归）。
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from evals.harness.report import render_report, summarize, write_report  # noqa: E402
from evals.harness.runner import run_all, write_results  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="TripFlow 离线评估")
    parser.add_argument("--json", type=Path, default=Path("evals/results/latest.json"))
    parser.add_argument("--report", type=Path, default=Path("evals/results/latest.md"))
    parser.add_argument("--baseline", type=Path, default=None, help="基线 JSON，用于对比")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args()

    results = asyncio.run(run_all())

    write_results(results, args.json)

    baseline = None
    if args.baseline and args.baseline.exists():
        baseline = json.loads(args.baseline.read_text(encoding="utf-8")).get("summary")

    # 记录本次 summary 到 json，便于下次作基线
    payload = json.loads(args.json.read_text(encoding="utf-8"))
    payload["summary"] = summarize(results)
    args.json.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    report_text = render_report(results, baseline)
    if args.report:
        write_report(results, args.report, baseline)
    if not args.quiet:
        print(report_text)

    print(f"\n结果已写入: {args.json}")
    if args.report:
        print(f"报告已写入: {args.report}")
    return 0 if all(r.ok for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
