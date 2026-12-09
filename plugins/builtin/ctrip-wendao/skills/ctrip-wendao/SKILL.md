---
name: ctrip-wendao
description: 用户查询机酒、火车、景点、攻略、签证或旅行建议时使用，返回携程问道的 Markdown 结果。
---

使用 `search_info`：

1. `query` 必须是用户的完整原句，保留地点、日期、预算、人数和偏好。
2. 只在没有平台授权时传入用户本轮明确给出的 `token`；正常情况下由宿主注入 Authorization 请求头。
3. 只展示返回 JSON 的 `result` 字段。链接和价格保持原样，不要改写或补全。
4. 返回 `NEEDS_AUTH` 时停止调用，并提示用户连接携程问道；不要重试。
5. 返回 `TIMEOUT` 或 `ERROR` 时如实说明本次没有取得结果。
