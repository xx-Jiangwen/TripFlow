"""脚本化 LLM —— 离线回放固定模型输出。

Phase 6 要求"缓存工具结果，固定数据快照和模型/Prompt 配置"。本模块提供
``ScriptedLLM``：按 system prompt 的稳定标记分派到 fixture 中预置的响应，
从而让编排层（路由、并行、校验、评分）可以在无 API key、无网络的情况下
端到端运行。

注意：离线模式衡量的是**结构与检索**质量（路由、耗时、来源可追溯性、
数据覆盖率），不衡量生成质量——生成质量必须在 live 模式下用真实模型测。
两者不可互相替代，报告里分别标注。
"""

import json
from dataclasses import dataclass, field
from pathlib import Path

from src.llm import LLMResponse, ToolCall

FIXTURE_DIR = Path(__file__).resolve().parent.parent / "fixtures"
# 新路线场景集的 fixture 目录。与场景目录一一对应（scenarios→fixtures、
# scenarios_multiagent→fixtures_multiagent），由 ``fixture_dir_for_scenario``
# 按场景文件所在目录推导——不用全局常量，否则两套场景会互相找不到 fixture，
# 且失败只表现为"缺 fixture"这种看起来像漏提交文件的错误。
FIXTURE_DIR_MULTIAGENT = Path(__file__).resolve().parent.parent / "fixtures_multiagent"


def fixture_dir_for_scenario(scenario_path: Path | None) -> Path:
    """由场景文件路径推导其 fixture 目录。

    约定：``evals/scenarios*/`` ↔ ``evals/fixtures*/``（``scenarios`` 前缀
    替换为 ``fixtures``）。场景文件缺失路径时退回默认目录，保持既有调用方
    无需改动。
    """
    if scenario_path is None:
        return FIXTURE_DIR
    name = scenario_path.parent.name
    if name.startswith("scenarios"):
        candidate = FIXTURE_DIR.parent / ("fixtures" + name[len("scenarios"):])
        if candidate.is_dir():
            return candidate
    return FIXTURE_DIR

# system prompt 稳定标记 → fixture 键。
# 这些标记取自各 agent 的 SYSTEM_PROMPT；一旦提示词改写，fixture 需要同步更新——
# 这正是评估可复现性应有的约束，不应被自动化掉。
_AGENT_MARKERS: list[tuple[str, str]] = [
    ("对话重写器", "query_rewrite"),
    ("判断用户是否想去旅游", "intent"),
    ("旅行参数提取助手", "param_extract"),
    # 旧版解析器。它是参数不完整路径的降级目标（``route_by_intent``
    # 返回 ``incomplete`` → ``parse`` 节点），此前**未登记**，于是任何
    # "参数不全"的场景在离线回放里都会直接抛 KeyError 而不是走完流程——
    # 需求澄清恰是新路线的核心，缺这个标记等于整条澄清路径无法评估。
    ("将用户自然语言转为结构化旅行约束的解析器", "parse"),
    ("旅行行程编排器", "plan"),
]


def _classify(system: str) -> str:
    for marker, key in _AGENT_MARKERS:
        if marker in system:
            return key
    raise KeyError(
        f"无法从 system prompt 识别 agent，fixture 需要更新。"
        f"prompt 开头: {system[:60]!r}"
    )


@dataclass
class LLMCallRecord:
    """一次模型调用的记录，供 trace 与成本统计使用。"""

    agent: str
    system_preview: str
    user_preview: str
    response_preview: str
    tool_call_names: list[str] = field(default_factory=list)


class ScriptedLLM:
    """按 fixture 回放响应的假 LLM。

    实现与 ``src.llm.LLM`` 相同的 ``chat`` / ``chat_with_tools`` 接口，
    因此可直接注入到现有 agent 中而无需改动生产代码。
    """

    def __init__(self, fixture: dict, *, scenario_id: str = "") -> None:
        self.fixture = fixture
        self.scenario_id = scenario_id
        self.calls: list[LLMCallRecord] = []
        self._plan_calls = 0
        self._turn = 0

    def set_turn(self, turn: int) -> None:
        """切到第 turn 轮（0 起）。

        多轮场景里同一个 agent 在不同轮次的响应往往不同——用户改口后，
        意图/参数提取的输出必须随之改变。fixture 用 ``<agent>@N`` 表达
        "第 N 轮用这个响应"，未声明 ``@N`` 的键在所有轮次通用，因此
        单轮 fixture 与既有场景完全不受影响。
        """
        self._turn = turn
        # plan 的顺序回放同样是"轮内"概念：第 2 轮的初版 → 修订版序列
        # 应该从第 2 轮自己的 [0] 开始，而不是接着第 1 轮的计数往下取。
        self._plan_calls = 0

    def _spec(self, agent: str):
        """取本轮的 fixture 响应。

        查找顺序：``<agent>@<turn>`` → ``<agent>``。前者用于多轮场景，
        后者是单轮 fixture 的既有写法，两者可混用（只为发生变化的那一轮
        声明 ``@N``）。
        """
        key = f"{agent}@{self._turn}"
        if key in self.fixture:
            return key, self.fixture[key]
        if agent in self.fixture:
            return agent, self.fixture[agent]
        raise KeyError(f"fixture 缺少 agent 键: {agent} (scenario={self.scenario_id})")

    @classmethod
    def from_file(cls, scenario_id: str, fixture_dir: Path | None = None) -> "ScriptedLLM":
        directory = fixture_dir or FIXTURE_DIR
        path = directory / f"{scenario_id}.llm.json"
        if not path.exists():
            raise FileNotFoundError(f"缺少 LLM fixture: {path}")
        return cls(json.loads(path.read_text(encoding="utf-8")), scenario_id=scenario_id)

    async def chat(self, system: str, user: str) -> str:
        agent = _classify(system)
        _key, spec = self._spec(agent)
        # list 表示按顺序回放：首次 plan 调用取 [0]，修订轮取 [1]，依此类推。
        # 这让 fixture 能表达"初版 → 修订版"的收敛过程。
        if isinstance(spec, list):
            idx = min(self._plan_calls, len(spec) - 1)
            if agent == "plan":
                self._plan_calls += 1
            response = spec[idx]
        else:
            response = spec
        self.calls.append(LLMCallRecord(
            agent=agent,
            system_preview=system[:80],
            user_preview=user[:120],
            response_preview=str(response)[:120],
        ))
        return response

    async def chat_with_tools(self, system: str, user: str, tools: list[dict] | None = None) -> LLMResponse:
        agent = _classify(system)
        _key, spec = self._spec(agent)
        tool_calls = None
        content = None
        if isinstance(spec, dict) and "tool_calls" in spec:
            tool_calls = [
                ToolCall(id=tc.get("id", "call_0"), name=tc["name"], arguments=json.dumps(tc["arguments"], ensure_ascii=False))
                for tc in spec["tool_calls"]
            ]
            content = spec.get("content")
        else:
            content = spec if isinstance(spec, str) else json.dumps(spec, ensure_ascii=False)
        self.calls.append(LLMCallRecord(
            agent=agent,
            system_preview=system[:80],
            user_preview=user[:120],
            response_preview=str(content or tool_calls)[:120],
            tool_call_names=[tc.name for tc in (tool_calls or [])],
        ))
        return LLMResponse(content=content, tool_calls=tool_calls)

    async def chat_stream(self, system: str, user: str):
        raise NotImplementedError("离线回放不支持流式")
