---
name: trip-workspace
description: 当用户要求保存或写入行程到旅行工作区时使用；这是写操作，必须由用户确认。
---

使用 `save_itinerary`：

1. `artifact_id` 必须是本轮已经展示给用户的 itinerary 卡片 id，不能编造。
2. `title` 可选；用户没有指定时省略，由宿主使用卡片标题。
3. 调用会先进入确认闸门。用户取消时结果状态为 `DENIED`，不要再次调用。
4. 只有宿主返回成功后才能告诉用户已保存。
