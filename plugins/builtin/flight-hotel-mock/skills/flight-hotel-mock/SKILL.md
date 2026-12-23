---
name: flight-hotel-mock
description: 当用户询问去某个城市的航班、机票或酒店住宿时使用，例如「东京有什么航班」「大阪住哪里」。返回的是演示数据。
---

使用 flight-hotel 连接器：
1. 航班用 `search_flights`，参数 `dest` 为目的地城市中文名，出发地 `origin` 可选。
2. 酒店用 `search_hotels`，参数 `city` 为城市中文名；可选 `keyword`（区域或地标）。
3. 结果是演示数据，不是真实报价；告诉用户这一点，不要把它当作预订依据。
4. 返回空结果时如实说明该城市暂无演示数据，不要换参数反复重试。
