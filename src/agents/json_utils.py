"""LLM 响应 JSON 解析工具 — 提取并校验模型输出的 JSON"""

import json
import re


def extract_json(text: str) -> dict:
    """从 LLM 响应中提取 JSON 对象。

    处理常见情况：
    - 纯 JSON 字符串
    - 被 ```json ... ``` 或 ``` ... ``` 包裹
    - 前后有解释性文字
    - 空字符串 / 全空白 → 抛 ValueError
    """
    if not text or not text.strip():
        raise ValueError("LLM 返回空响应")

    text = text.strip()

    # 移除 markdown 代码围栏
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()

    # 直接尝试整体解析
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass

    # 提取第一个 {...} 或 [...] 平衡块
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        if start == -1:
            continue
        depth = 0
        in_str = False
        escape = False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if escape:
                    escape = False
                elif ch == "\\":
                    escape = True
                elif ch == '"':
                    in_str = False
            else:
                if ch == '"':
                    in_str = True
                elif ch == opener:
                    depth += 1
                elif ch == closer:
                    depth -= 1
                    if depth == 0:
                        candidate = text[start:i + 1]
                        try:
                            return json.loads(candidate)
                        except json.JSONDecodeError:
                            break
        if depth == 0:
            break

    raise ValueError(f"LLM 输出中未找到合法 JSON: {text[:200]}...")