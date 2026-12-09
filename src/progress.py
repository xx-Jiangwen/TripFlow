"""Agent 进度实时存储 — 内存 Dict，keyed by request_id"""

import time
from typing import TypedDict


class StepProgress(TypedDict, total=False):
    step: int
    name: str
    desc: str      # 面向用户的进行中文案（AGENT_STEPS[i]["desc"]），下面 init_progress 必须带上
    status: str  # pending | active | done
    thinking: str
    done_desc: str


# 全局进度存储，key=request_id → list[StepProgress]
_store: dict[str, list[StepProgress]] = {}

# 默认 4 个 Agent 步骤定义
#
# ⚠️ 这里是与用户直接见面的文案：前端把 ``desc`` 原样渲染进"执行详情"
# （App.vue 的 ``{{step.desc||step.name}}``），**不是内部日志**。此前写的是
# "Scanning flights and hotels..." / "Flights, hotels & attractions found."
# —— 新路线（2026-11-04 换向）已不做机酒搜索，也不再承诺比价，那是对用户的
# 虚假承诺。前端一度也有一份拷贝，而**改掉的是前端那份**（且那份后来随重构
# 被删），用户看到的始终是这一份。文案只留一处，就是这个原因。
AGENT_STEPS = [
    {"step": 0, "name": "Intent Analyst", "desc": "Parsing your travel intent..."},
    {"step": 1, "name": "Search Agent", "desc": "Scanning attractions & points of interest..."},
    {"step": 2, "name": "Knowledge Agent", "desc": "Retrieving travel guides..."},
    {"step": 3, "name": "Planner Agent", "desc": "Synthesizing daily itinerary..."},
]

DONE_DESCS = [
    "Parsed: destination, dates, interests.",
    "Attractions & points of interest found.",
    "Top-rated spots and tips retrieved.",
    "Itinerary ready!",
]


def init_progress(request_id: str) -> list[StepProgress]:
    """初始化请求的 4 个 Agent 步骤（全部 pending）"""
    # ⚠️ 这里必须带上 ``desc``。此前只存了 ``name`` 和 ``done_desc``，
    # 于是 AGENT_STEPS 里那句面向用户的话（"Scanning attractions & points of
    # interest..."）**从未到达过用户**：/api/progress 返回的条目里没有 desc，
    # 前端取不到就回退显示 ``Search Agent`` / ``Knowledge Agent`` 这类内部英文名。
    # 上面那段"文案只留一处"的注释因此是失效的——改的是没人读到的那一份。
    steps = [
        {"step": s["step"], "name": s["name"], "desc": s["desc"],
         "status": "pending", "thinking": "", "done_desc": DONE_DESCS[i]}
        for i, s in enumerate(AGENT_STEPS)
    ]
    _store[request_id] = steps
    # 30 分钟后自动清理
    return steps


def set_step_active(request_id: str, step: int, thinking: str = ""):
    """将指定步骤设为 active，可选传入思考过程"""
    if request_id in _store and step < len(_store[request_id]):
        _store[request_id][step]["status"] = "active"
        if thinking:
            _store[request_id][step]["thinking"] = thinking


def set_step_done(request_id: str, step: int, thinking: str = ""):
    """将指定步骤设为 done"""
    if request_id in _store and step < len(_store[request_id]):
        _store[request_id][step]["status"] = "done"
        if thinking:
            _store[request_id][step]["thinking"] = thinking


def get_progress(request_id: str) -> list[StepProgress] | None:
    """获取请求的进度"""
    return _store.get(request_id)


def cleanup_progress(request_id: str):
    """清理请求的进度数据"""
    _store.pop(request_id, None)