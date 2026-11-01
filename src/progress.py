"""Agent 进度实时存储 — 内存 Dict，keyed by request_id"""

import time
from typing import TypedDict


class StepProgress(TypedDict, total=False):
    step: int
    name: str
    status: str  # pending | active | done
    thinking: str
    done_desc: str


# 全局进度存储，key=request_id → list[StepProgress]
_store: dict[str, list[StepProgress]] = {}

# 默认 4 个 Agent 步骤定义
AGENT_STEPS = [
    {"step": 0, "name": "Intent Analyst", "desc": "Parsing your travel intent..."},
    {"step": 1, "name": "Search Agent", "desc": "Scanning flights and hotels..."},
    {"step": 2, "name": "Knowledge Agent", "desc": "Retrieving travel guides..."},
    {"step": 3, "name": "Planner Agent", "desc": "Synthesizing daily itinerary..."},
]

DONE_DESCS = [
    "Parsed: destination, budget, interests.",
    "Flights, hotels & attractions found.",
    "Top-rated spots and tips retrieved.",
    "Itinerary ready!",
]


def init_progress(request_id: str) -> list[StepProgress]:
    """初始化请求的 4 个 Agent 步骤（全部 pending）"""
    steps = [
        {"step": s["step"], "name": s["name"], "status": "pending", "thinking": "", "done_desc": DONE_DESCS[i]}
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