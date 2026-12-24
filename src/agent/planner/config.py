"""宿主轻量 planner 的运行限制。

限制集中在这里，既方便部署时通过环境变量调整，也避免旧 LangGraph 配置模块
继续成为运行时依赖。
"""

from __future__ import annotations

import os


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        return max(0, int(raw))
    except ValueError:
        return default


def _float_env(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


# 定向修订的最大轮数。达上限后返回部分结果，不再重试。
MAX_REVISION_ROUNDS = _int_env("TRIPFLOW_MAX_REVISION_ROUNDS", 2)

# 单个检索任务的超时（秒）。景点与攻略分支各自计时，互不阻断。
RETRIEVAL_TIMEOUT_S = _float_env("TRIPFLOW_RETRIEVAL_TIMEOUT_S", 20.0)

