"""轻量状态变更分类器 — 判断是否要记住，解析为结构化指令"""
import re
from enum import Enum
from pydantic import BaseModel
from src.memory.models import MemoryEvent


class ActionType(str, Enum):
    UPDATE_DIETARY = "update_dietary"
    UPDATE_STYLE = "update_style"
    UPDATE_BUDGET = "update_budget"
    UPDATE_INTERESTS = "update_interests"
    ADD_NOTE = "add_note"
    ADD_HISTORY = "add_history"


class MemoryCommand(BaseModel):
    action: ActionType
    user_id: str
    value: dict
    confidence: float = 1.0


class Classifier:
    """轻量规则分类器（后续可升级为小模型）"""

    # 饮食禁忌关键词
    DIETARY_PATTERNS = [
        re.compile(r"不[能吃喝用]?\s*(海鲜|肉|辣|猪|牛|羊|鸡|奶|蛋|麸质|花生|坚果)"),
        re.compile(r"(素食|纯素|清真|过敏|忌口)"),
        re.compile(r"不(吃|喝|要)\s*(海鲜|肉|辣|猪|牛|羊|鸡|奶|蛋)"),
    ]

    # 预算变更关键词
    BUDGET_PATTERNS = [
        re.compile(r"预算[是大约约]?\s*(\d+)"),
        re.compile(r"(\d+)\s*[元块]以内"),
        re.compile(r"太贵|便宜点|省钱|省点"),
    ]

    def should_remember(self, event: MemoryEvent) -> bool:
        """判断是否包含需要记住的新事实"""
        text = event.query
        for pat in self.DIETARY_PATTERNS:
            if pat.search(text):
                return True
        for pat in self.BUDGET_PATTERNS:
            if pat.search(text):
                return True
        if any(kw in text for kw in ["放慢", "加快", "改主意", "不去", "换一个", "重新"]):
            return True
        return False

    def parse(self, event: MemoryEvent) -> list[MemoryCommand]:
        """解析为结构化指令列表"""
        commands = []
        text = event.query

        for pat in self.DIETARY_PATTERNS:
            m = pat.search(text)
            if m:
                restricted = m.group(1) if m.lastindex else m.group(0)
                commands.append(MemoryCommand(
                    action=ActionType.UPDATE_DIETARY,
                    user_id=event.user_id,
                    value={"dietary_restrictions": [restricted]},
                    confidence=0.9,
                ))
                break

        for pat in self.BUDGET_PATTERNS:
            m = pat.search(text)
            if m:
                budget = m.group(1) if m.lastindex else 0
                if budget:
                    commands.append(MemoryCommand(
                        action=ActionType.UPDATE_BUDGET,
                        user_id=event.user_id,
                        value={"budget_pref_cny": int(budget)},
                        confidence=0.8,
                    ))
                break

        return commands


def make_default_callback(redis_store, mysql_store, es_store, embedder):
    """创建默认的 MQ 消费回调"""
    classifier = Classifier()

    async def callback(event: MemoryEvent):
        if not classifier.should_remember(event):
            return
        commands = classifier.parse(event)
        for cmd in commands:
            if cmd.action == ActionType.UPDATE_DIETARY:
                profile = await mysql_store.get_profile(cmd.user_id)
                if profile:
                    existing = set(profile.dietary_restrictions)
                    existing.update(cmd.value.get("dietary_restrictions", []))
                    profile.dietary_restrictions = list(existing)
                    await mysql_store.upsert_profile(profile)
                await redis_store.delete_temp_cache(cmd.user_id)
            elif cmd.action == ActionType.UPDATE_BUDGET:
                profile = await mysql_store.get_profile(cmd.user_id)
                if profile:
                    profile.budget_pref_cny = cmd.value.get("budget_pref_cny")
                    await mysql_store.upsert_profile(profile)
                await redis_store.delete_temp_cache(cmd.user_id)

    return callback