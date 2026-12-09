"""fixture 自洽性检查。

动机：手工书写的 fixture 很容易出现算术不自洽（每日花费 ≠ 条目之和）。
这种错误会让校验器报出 `cost_*_inconsistent`，看起来像"系统的问题"，
实际是 fixture 的问题——曾两次污染基线。

把这段检查自动化，比反复靠人眼核对可靠。
"""

import json
from pathlib import Path

from evals.harness.llm_stub import FIXTURE_DIR


def lint_itinerary_payload(payload: dict) -> list[str]:
    """检查一份 planner 输出的算术自洽性。"""
    problems: list[str] = []
    days = payload.get("days") or []

    for d in days:
        idx = d.get("day_index")
        day_cost = d.get("cost_estimate", 0)
        item_sum = sum(i.get("cost", 0) for i in d.get("items") or [])
        if d.get("items") and abs(item_sum - day_cost) > 1.0:
            problems.append(
                f"day {idx}: 条目花费之和 {item_sum} ≠ 当日花费 {day_cost}"
            )

    declared_total = payload.get("total_cost_estimate", 0)
    day_sum = sum(d.get("cost_estimate", 0) for d in days)
    if days and abs(day_sum - declared_total) > 1.0:
        problems.append(f"逐日之和 {day_sum} ≠ 总花费 {declared_total}")

    # day_index 必须从 1 连续
    expected = list(range(1, len(days) + 1))
    actual = [d.get("day_index") for d in days]
    if actual != expected:
        problems.append(f"day_index 不连续: {actual} != {expected}")

    return problems


def lint_fixture(path: Path) -> list[str]:
    """检查一个 fixture 文件里所有 planner 响应。"""
    problems: list[str] = []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return [f"JSON 解析失败: {e}"]

    spec = data.get("plan")
    if spec is None:
        return [f"缺少 plan 键"]

    variants = spec if isinstance(spec, list) else [spec]
    for i, variant in enumerate(variants):
        if not isinstance(variant, str):
            problems.append(f"plan[{i}] 不是字符串")
            continue
        try:
            payload = json.loads(variant)
        except json.JSONDecodeError as e:
            problems.append(f"plan[{i}] 内嵌 JSON 解析失败: {e}")
            continue
        for p in lint_itinerary_payload(payload):
            problems.append(f"plan[{i}]: {p}")
    return problems


def default_fixture_dirs() -> list[Path]:
    """**全部**需要检查的 fixture 目录（新旧两套）。"""
    from evals.harness.llm_stub import FIXTURE_DIR_MULTIAGENT

    return [FIXTURE_DIR, FIXTURE_DIR_MULTIAGENT]


def lint_all(fixture_dir: Path | None = None) -> dict[str, list[str]]:
    """检查全部 fixture，返回 {文件名: [问题]}。只含出现问题的文件。

    不传 ``fixture_dir`` 时检查**两套目录**（旧基线 + 新多城市场景）。

    此前只扫旧目录，于是新集的 fixture 从未被这项检查覆盖——新增的
    ``japan-unbooked-no-fabrication`` 带着"日花费 1800 ≠ 条目之和 1200"
    的不自洽跑了很多轮，没有任何东西报错。这正是本模块存在要防的那类问题
    （fixture 的账目错会被读成系统的 ``cost_*_inconsistent``），却因为它
    长在新目录里而漏网。**检查范围必须覆盖所有 fixture，不能按目录挑。**
    """
    if fixture_dir is not None:
        dirs = [fixture_dir]
    else:
        dirs = default_fixture_dirs()

    results: dict[str, list[str]] = {}
    for directory in dirs:
        if not Path(directory).is_dir():
            continue
        for path in sorted(Path(directory).glob("*.llm.json")):
            problems = lint_fixture(path)
            if problems:
                # 两套目录可能有同名 fixture，加目录名前缀避免互相覆盖
                results[f"{Path(directory).name}/{path.name}"] = problems
    return results
