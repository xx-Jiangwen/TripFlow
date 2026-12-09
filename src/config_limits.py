"""运行限制配置。

路线文档 Phase 2 要求"增加调用预算或最大并发配置，避免成本和服务压力无限增长"，
Phase 4 要求"限制修订轮数；达到上限后返回部分结果和未解决问题"。集中在此便于调整与测试。
"""

import os


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError:
        return default


# 定向修订的最大轮数。达上限后返回部分结果，不再重试。
MAX_REVISION_ROUNDS = _int_env("TRIPFLOW_MAX_REVISION_ROUNDS", 2)

# 单个检索任务的超时（秒）。超时记为 timeout 状态，不阻断其他分支，
# 也不让请求无限挂起——外部数据源慢不能拖垮整个规划。
RETRIEVAL_TIMEOUT_S = _float_env("TRIPFLOW_RETRIEVAL_TIMEOUT_S", 20.0)

# 并行检索的最大并发数。当前任务数（4）与之相当，但外部数据源增加后
# 这是防止成本与服务压力失控的闸门，因此显式配置而非依赖任务数天然有界。
MAX_PARALLEL_RETRIEVALS = _int_env("TRIPFLOW_MAX_PARALLEL_RETRIEVALS", 4)
