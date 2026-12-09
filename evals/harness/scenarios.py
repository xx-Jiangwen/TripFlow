"""离线场景集加载。

场景是 YAML，只描述"输入 + 期望"，不含任何执行细节。
这样同一份场景既能用于离线回放，也能在接入真实 LLM 后直接跑 live 对比。
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

if TYPE_CHECKING:
    from evals.harness.runner import RunResult


SCENARIO_DIR = Path(__file__).resolve().parent.parent / "scenarios"
# 新路线（Multi-Agent：需求澄清 + 多城市规划）场景集，与旧基线**分目录隔离**。
# 分目录而不是混放：旧 4 场景衡量的是机酒比价型链路，与新指标不可直接比较
# （新路线 §M0）。混在一起会让"通过率"这个数字失去含义——两个分母里的
# 场景根本不在考同一件事。
SCENARIO_DIR_MULTIAGENT = Path(__file__).resolve().parent.parent / "scenarios_multiagent"


@dataclass
class Scenario:
    id: str
    stage: str
    turns: list[str]
    expect: dict[str, Any] = field(default_factory=dict)
    notes: str = ""
    path: Path | None = None

    @property
    def query(self) -> str:
        """当前实现为单轮；多轮在 Phase 1 落地后返回完整 turns。"""
        return self.turns[0] if self.turns else ""

    @property
    def days(self) -> int | None:
        return self.expect.get("days")

    @property
    def budget_cny(self) -> int | None:
        return self.expect.get("budget_cny")

    @property
    def dest(self) -> str | None:
        return self.expect.get("dest")

    @property
    def locks(self) -> list[dict]:
        return self.expect.get("locks") or []

    @property
    def requires(self) -> list[str]:
        return self.expect.get("requires") or []

    @property
    def skips(self) -> list[str]:
        return self.expect.get("skips") or []

    @property
    def max_revision_rounds(self) -> int:
        """场景允许的最大修订轮数。

        默认 2，与 `src/config_limits.py` 的 `MAX_REVISION_ROUNDS` 保持一致；
        场景显式声明时以场景为准，用于验证"达到上限后不无限循环"。
        """
        return self.expect.get("max_revision_rounds", 2)

    @property
    def expect_revision_converged(self) -> bool | None:
        """显式声明"修订应当收敛"。未声明则不做断言。"""
        return self.expect.get("revision_converged")

    @property
    def expect_asks_user(self) -> bool:
        """本场景是否**应当**向用户追问（而不是直接失败/空回复）。

        新路线的核心是需求澄清，而"该问却没问"此前完全不可观测：参数未
        收集完整时系统返回空 reply，把澄清问题写进 errors 日志，所有内部
        指标都正常。声明 true 时断言系统确实给了用户一句可读的追问。
        """
        return bool(self.expect.get("expect_asks_user"))

    @property
    def expect_no_itinerary(self) -> bool:
        """本场景是否**不得**产出行程。

        用于"信息不足时不许猜"的断言：用户没说城市就生成一份东京行程，
        看起来像系统很有用，实际是把猜测当成了用户的旅行计划。
        """
        return bool(self.expect.get("expect_no_itinerary"))

    @property
    def expect_itinerary(self) -> bool:
        """本场景是否**应当**产出行程（阳性对照）。

        与 ``expect_no_itinerary`` 互为反向。存在的理由：新集里全是
        "尚未实现"的红测，没有任何东西能挡住"为了修澄清把完整路径改坏"。
        改造路由时，最容易误伤的就是信息一次给全的路径。
        """
        return bool(self.expect.get("expect_itinerary"))

    @property
    def allow_node_errors(self) -> bool:
        """是否允许运行期出现节点异常。

        默认**不允许**：产出行程不等于运行正常。把路由改动误伤后，``parse``
        节点抛了异常，但它只返回 ``errors``、不清空已有 ``parsed``，于是流程
        用旧参数跑完、行程照常生成，场景依然 PASS。异常只躺在日志里。封住它
        的是"有节点报错就不算通过"。详见 ``RunResult.failed_nodes`` 的可达性说明。
        """
        return bool(self.expect.get("allow_node_errors"))

    @property
    def forbid_item_types(self) -> list[str]:
        """行程中**不得出现**的条目类型（新路线 §2.1：不虚构机酒）。

        用户没订机酒时，生成 ``stay`` / ``transport`` 条目就是虚构——哪怕
        它挂着 ``search:*`` 来源。来源可信只说明"这条数据取自某个检索结果"，
        不说明"用户确实订了这家酒店"。新路线的口径是：未订的机酒不得作为
        行程条目出现，应标为待用户确认。
        """
        return list(self.expect.get("forbid_item_types") or [])

    @property
    def expect_cancelled(self) -> bool | None:
        """场景是否**应当**被判定为用户取消。未声明则不断言。

        三态而非布尔：多数场景与取消无关，声明 false 会把"恰好没触发"
        当成断言通过，声明 true 又会误伤。未声明即不管。
        """
        v = self.expect.get("expect_cancelled")
        return None if v is None else bool(v)

    @property
    def require_item_types(self) -> list[str]:
        """行程**必须包含**的条目类型（正向对照，防止"什么都不生成"也算过）。

        只断言"不得有 stay"的测试会把"行程整个空掉"判为通过——那不是修复，
        是把能力删掉。配上这一条，场景要求的是**正确地不生成**，而不是不生成。
        """
        return list(self.expect.get("require_item_types") or [])

    def check_run(self, r: "RunResult") -> list[str]:
        """本场景对运行结果的断言，返回失败描述。

        放在 Scenario 侧而不是 runner 里：场景知道自己的期望，runner 只负责
        执行与观测。新增期望时两边各改一处，不会互相污染。
        """
        failures: list[str] = []
        if r.locks_expected:
            # 真值口径：用场景声明的锁定项校验行程，而非系统自己识别的锁定项。
            # 若系统漏识别锁定项，流水线内部校验会"自证清白"通过，只有真值能抓到。
            if r.scenario_validation_passed is False:
                for code, n in sorted((r.scenario_issue_codes or {}).items()):
                    failures.append(f"校验失败(真值口径): {code}×{n}")
        # 修订轮数上限：场景声明的轮数就是"允许试几次"，超了说明没能兜住。
        if r.revision_rounds > self.max_revision_rounds:
            failures.append(
                f"修订轮数超上限: {r.revision_rounds} > {self.max_revision_rounds}"
            )
        # 只在场景显式声明时断言收敛，否则未触发修订的场景会被误判。
        if self.expect_revision_converged is not None:
            if r.revision_converged != self.expect_revision_converged:
                failures.append(
                    f"修订收敛不符: 期望 {self.expect_revision_converged}，"
                    f"实际 {r.revision_converged}"
                )
        # 应当追问却以空回复/错误结束：用户什么都没收到。
        # 这条断言的是**用户可见行为**，不是内部状态——两者可以完全脱节：
        # 内部 errors 里明明写着"请确认目的地"，而 reply 是空串。
        if self.expect_asks_user and r.failed_asking:
            failures.append("应向用户追问，却返回了空回复并已中止")
        # 信息不足时不得产出行程：猜出来的行程比"没有行程"更糟——
        # 它看起来像一份真实计划，用户可能真的照着走。
        if self.expect_no_itinerary and r.days_actual:
            failures.append(
                f"信息不足却生成了 {r.days_actual} 天行程（应为拒绝生成并追问）"
            )
        # 信息完整时必须产出行程：这是阳性对照，防止修澄清时误伤完整路径。
        if self.expect_itinerary and not r.days_actual:
            failures.append("信息完整却未生成行程（完整路径被改坏）")
        # 信息完整时不得追问：多问一次就是一次无谓的往返。
        if self.expect_asks_user is False and r.param_complete is False:
            failures.append("信息已完整，却被判定为需要追问")
        # 运行期有节点报错就不算通过——**产出行程不等于运行正常**。
        # 这条与上面几条是正交的：行程可能照常生成（旧参数被沿用），
        # 场景却已经悄悄发生了异常。只断言结果会漏掉过程。
        if not self.allow_node_errors and r.failed_nodes:
            n = len(r.failed_nodes)
            failures.append(f"运行期出现 {n} 项节点故障: {r.failed_nodes[0]}")
        # 未预订的机酒不得成为行程条目（新路线 §2.1）。
        # 与"来源可追溯"是两件事：一条 stay 即使挂着 search:* 编号，也仍然是
        # 系统替用户"安排"了一家他并没有订的酒店。
        for t in self.forbid_item_types:
            if r.item_types.get(t):
                failures.append(
                    f"生成了 {r.item_types[t]} 条 {t} 条目（用户未确认预订，不得虚构）"
                )
        # 正向对照：必须真的产出内容，否则"什么都不生成"会伪装成"正确不生成"。
        for t in self.require_item_types:
            if not r.item_types.get(t):
                failures.append(f"缺少应有的 {t} 条目（不是不生成机酒，是整个行程空了）")
        # 改口不得被当作取消（M5 前置）。断言的是**具体错误**，不是"必须改好"：
        # "不去东京了，改去大阪"是替换目的地，不是放弃旅行。
        if self.expect_cancelled is False and r.cancelled:
            failures.append("改口被误判为取消旅行：系统结束会话，用户想换城市却什么也没得到")
        if self.expect_cancelled is True and not r.cancelled:
            failures.append("声明应判定为取消，实际未判定")
        # 静默丢弃：信息已齐全却既无行程也无回复。它比"生成错误行程"更隐蔽——
        # 报告里所有字段都"正常为空"，看起来只是没做完。
        if r.silent_drop:
            failures.append("参数已齐全却无行程也无回复：本轮输入被静默丢弃")
        return failures


def load_scenario(path: Path) -> Scenario:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if "id" not in data:
        raise ValueError(f"场景缺少 id 字段: {path}")
    if not data.get("turns"):
        raise ValueError(f"场景缺少 turns 字段: {path}")
    return Scenario(
        id=data["id"],
        stage=data.get("stage", "unknown"),
        turns=list(data["turns"]),
        expect=data.get("expect") or {},
        notes=data.get("notes") or "",
        path=path,
    )


def load_all(scenario_dir: Path | None = None) -> list[Scenario]:
    """按文件名排序加载全部场景，保证跨运行顺序稳定。"""
    directory = scenario_dir or SCENARIO_DIR
    paths = sorted(directory.glob("*.yaml"))
    if not paths:
        raise FileNotFoundError(f"未找到任何场景: {directory}")
    return [load_scenario(p) for p in paths]


def load_all_multiagent() -> list[Scenario]:
    """加载新路线（Multi-Agent）场景集。

    与 ``load_all()`` 分开，是因为两套场景的分母不同：旧集衡量机酒比价
    链路，新集衡量需求澄清与多城市规划。合并统计会让通过率失去意义。
    """
    return load_all(SCENARIO_DIR_MULTIAGENT)
