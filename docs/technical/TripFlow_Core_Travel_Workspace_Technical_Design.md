# TripFlow 核心旅行工作区技术设计

> **文档定位**：定义旅行、可编辑行程和旅行资料夹的后端数据、API 与前端实现边界。  
> **创建日期**：2026-11-03  
> **状态**：技术设计初稿；基于当前仓库实现情况编写。  
> **配套产品规划**：[TripFlow_Core_Travel_Product_Plan.md](../product/TripFlow_Core_Travel_Product_Plan.md)  
> **范围约定**：本文仅覆盖不依赖 AI 的核心旅行工作区，不定义 Agent/助手读取或修改工作区的协议。

---

## 1. 目标与非目标

### 1.1 目标

- 为每趟旅行提供持久化的核心记录。
- 支持按日期管理并编辑行程项目。
- 支持在一趟旅行下保存和维护旅行资料。
- 前端的列表、地图、详情和导出读取同一份已保存数据。
- 页面刷新、会话结束或后端重启后，用户创建的数据仍可恢复。
- 在现有 Python/FastAPI、Vue 3 和 MySQL 基础设施上增量实现。

### 1.2 非目标

- AI/Agent 规划、建议、自动修改和审批协议。
- 实时航班、酒店库存或第三方预订。
- 文件对象存储、订单图片 OCR、邮箱导入。
- 多人协同、评论、投票、离线编辑和冲突合并。
- 预算记账、分账和准备清单。

---

## 2. 当前技术基线与迁移理由

| 层 | 当前实现 | 本设计的演进方向 |
|---|---|---|
| API | FastAPI，主要有 `/api/plan`、`/api/chat`、SSE 等生成/对话接口 | 新增以 Trip 为根的持久化资源 API；保持生成接口与 CRUD 职责分开 |
| 后端模型 | Pydantic `Itinerary`、`DayPlan`、`PlanItem` | 引入持久化领域模型，补充 ID、所属 Trip、排序和时间戳 |
| 前端 | Vue 3；聊天页展示行程和地图 | 增加旅行列表/旅行详情工作区；行程卡片改为读取和编辑持久化对象 |
| 数据库 | Docker Compose 启动 MySQL；当前 SQL 表主要为 users、user_profiles、travel_history | 新增 trips、itinerary_days、itinerary_items、travel_documents 表 |
| 会话 | Redis 保存对话；`ChatSession` 中的 itinerary 保存在进程内会话对象 | 持久化旅行数据不能依赖 Redis 对话或 Python 进程内存 |

当前 `ChatSession.itinerary` 不属于稳定的旅行持久层：会话索引 `_sessions` 是进程内字典，MySQL 的 `travel_history` 也不是完整行程和资料夹的存储。因此，新增工作区数据应有单独的 MySQL 表、Store 和 API。

---

## 3. 架构边界

```text
Vue 3 前端
├── 旅行列表
├── 旅行详情
│   ├── 行程编辑器
│   ├── 地图视图
│   └── 旅行资料夹
└── API Client / 页面状态
        │ HTTP + JSON
        ▼
FastAPI
├── Request/Response Schema（Pydantic）
├── Trip / Itinerary / Document Service（业务规则与事务）
├── Store/Repository（SQL 持久化）
└── MySQL
```

职责约束：

- **Router**：解析请求、调用 Service、返回响应和正确的 HTTP 状态码。
- **Service**：校验业务规则、控制事务、检查父子关系和删除行为。
- **Store/Repository**：执行 SQL 与行映射，不承载 HTTP 逻辑。
- **Pydantic Schema**：区分创建、更新、读取模型，校验 API 输入。
- **前端**：持有当前页面状态并调用 API；不以浏览器内存作为持久数据源。
- **MySQL**：Trip、行程和资料的事实来源。
- **Redis**：继续服务短期对话，不存 Trip 工作区的唯一副本。
- **Elasticsearch/Chroma**：不存工作区的规范数据。

首期不要求建立通用 Repository 框架。按 Trip、行程项和资料夹的需求实现简单 Store 即可。

---

## 4. 数据模型与关系

### 4.1 关系图

```text
Trip 1 ───── N ItineraryDay 1 ───── N ItineraryItem
  │                                           ▲
  └────────────── N TravelDocument ───────────┘
                         可选关联某个行程项目
```

资料可归属整趟 Trip，并可选关联到某个 ItineraryDay 或 ItineraryItem。引用的子对象必须属于同一个 Trip。

### 4.2 trips

建议字段：

| 字段 | SQL 类型建议 | 说明 |
|---|---|---|
| `trip_id` | `CHAR(36)` | UUID 主键，由应用层创建 |
| `title` | `VARCHAR(160)` | 旅行名称，必填 |
| `destinations` | `JSON` | 目的地数组，首期允许一个或多个城市名 |
| `start_date` | `DATE NULL` | 旅行开始日期 |
| `end_date` | `DATE NULL` | 旅行结束日期 |
| `notes` | `TEXT NULL` | 旅行备注 |
| `created_at` | `DATETIME(3)` | 创建时间，UTC 存储 |
| `updated_at` | `DATETIME(3)` | 最后更新时间，UTC 存储 |
| `version` | `INT` | 乐观并发版本，初始 1 |

日期约束：两端日期都存在时 `end_date >= start_date`。暂时允许日期未知。

### 4.3 itinerary_days

| 字段 | SQL 类型建议 | 说明 |
|---|---|---|
| `day_id` | `CHAR(36)` | UUID 主键 |
| `trip_id` | `CHAR(36)` | 所属旅行，外键 |
| `day_date` | `DATE NULL` | 对应日期；未定日期可为空 |
| `day_index` | `SMALLINT UNSIGNED` | 在 Trip 内从 1 起的顺序 |
| `notes` | `TEXT NULL` | 当日备注 |
| `created_at` / `updated_at` | `DATETIME(3)` | 创建/更新时间 |
| `version` | `INT` | 乐观并发版本 |

约束：`UNIQUE(trip_id, day_index)`；有日期时可另设适当唯一性约束，避免同一旅行重复日期。

### 4.4 itinerary_items

| 字段 | SQL 类型建议 | 说明 |
|---|---|---|
| `item_id` | `CHAR(36)` | UUID 主键 |
| `trip_id` | `CHAR(36)` | 冗余保存，便于校验和按 Trip 查询 |
| `day_id` | `CHAR(36)` | 所属日期，外键 |
| `item_type` | `VARCHAR(24)` | poi / transport / meal / stay / note |
| `title` | `VARCHAR(200)` | 项目名称，必填 |
| `start_time` | `TIME NULL` | 当地时间；首期不保存跨时区时间戳 |
| `end_time` | `TIME NULL` | 可选结束时间 |
| `duration_min` | `SMALLINT UNSIGNED NULL` | 可选预计时长 |
| `place_name` | `VARCHAR(200) NULL` | 地点名称 |
| `address` | `VARCHAR(500) NULL` | 地址 |
| `lat` / `lng` | `DECIMAL(10,7) NULL` / `DECIMAL(10,7) NULL` | 坐标；两者同时为空或同时存在 |
| `notes` | `TEXT NULL` | 用户备注 |
| `sort_order` | `INT UNSIGNED` | 当日顺序 |
| `created_at` / `updated_at` | `DATETIME(3)` | 创建/更新时间 |
| `version` | `INT` | 乐观并发版本 |

约束：`day_id` 指向的日期必须属于同一 `trip_id`；同一天的 `sort_order` 唯一且连续。`start_time`、`end_time`、`duration_min` 是与 `sort_order` 分开的物理列；只有显式的“相邻重排”动作会交换开始时间槽（见 §5.2），修改名称、位置或移动日期不会隐式改写时间。逻辑顺序则必须遵守下面的时间轴不变量。

#### 4.4.1 当日 canonical 时间轴

- 保留当前有序序列的 T（有效 `start_time`）/U（无有效时间）槽位模式；把定时项目按开始时刻稳定升序后依次填入 T 槽，把无时间项目按原相对顺序填入 U 槽。无时间项目因而可以位于任意位置，手动穿插的 `T,U,T` 在刷新和 GET 后保持。
- 新建/保存/导入没有既有穿插模式的默认序列是“定时项目在前、无时间项目在后”；默认追加的酒店仍在末尾。**缺省位置**的创建/移动是默认追加：无时间项插到末尾 `len(rows)`，定时项插到末尾连续 U 块之前 `len(rows)-trailing_untimed_count`，随后才按 T 槽排序，所以 `[t8,hotel]` 默认追加 `t10` 得 `[t8,t10,hotel]`，追加 `t7` 得 `[t7,t8,hotel]`，仅酒店日追加 `t8` 得 `[t8,hotel]`。**显式** `sort_order`/`position` 则先按调用方给定位置建立 T/U 槽位模式再规范化（例如显式把 timed 放到酒店之后会保留该穿插模式）；无时间项可插入任意位置，定时项仍只在 T 槽内按时间落位。
- 编辑开始时间导致 T/U 状态变化时，同一规范化算法以编辑后序列为基础重建槽位：其他无时间项不因定时排序被重排，新无时间的项目留在原槽，新定时的项目进入 T 槽按时间排序。删除仅移除目标槽后重排 T 槽；空日/新日按输入顺序建立模式。开始时间相同或同为无时间时稳定保留调用前相对顺序；批量导入以 artifact 数组顺序为原相对顺序。
- 排序只检查 `start_time`。`end_time < start_time` 的跨午夜项目仍在 23:00 等开始时刻就位；结束时间不把项目移到次日。`end_time` 的既有模 24 小时语义保持不变，跨时区/国际航班不按此时钟做时区换算。
- `sort_order` 由 canonical 顺序生成并连续为 `0..n-1`。GET/详情对尚未回填的旧数据可返回按时间轴重新编号的只读视图，但不修改数据库；只有显式回填或发生一次真实写入时才持久化新顺序。
- 所有 Store 写路径在同一事务内锁住相关日期并重新规范化。旧客户端 `PATCH sort_order` 仍被接受：无时间项目可通过它插入任意合法槽位（包括酒店越过定时项目），定时项目仍不能在 T 槽内越过更早项目。`move.position` 同样可为无时间项建立目标槽位，定时项目按目标日 T 槽时间落位。创建、删除、保存 artifact、只读视图和审计脚本使用同一个槽位算法，不能把合法酒店穿插误判为乱序或拉回末尾。
- `notes` 含独立 `confirmed:flight` token（大小写不敏感；前后可为空格、`·` 等非字母数字分隔，`notconfirmed:flight`/`confirmed:flights`/`confirmed:flight_extra` 不算）的项目是固定航班。固定航班禁止相邻上移/下移、被其它项目越过、旧 `PATCH sort_order`、`reorder` 和任何 `move`（含跨日）；前后端及审计使用同一精确边界。固定航班仍允许普通编辑和删除；编辑时间后它作为定时项目仍参与 T 槽时间排序。编辑固定项的 `notes` 时，后端若发现新文本没有精确 token，会保留用户文本并追加 ` · confirmed:flight`（清空时恢复为仅 marker），不能靠清空/改写备注解除保护。普通项目若主动写入精确 token 会被视为固定航班；历史上没有 marker 的航班不受保护，其它项目仍可通过合法时间排序越过它们，若需“绝对位置不变”另需独立不可编辑字段。

### 4.5 travel_documents

| 字段 | SQL 类型建议 | 说明 |
|---|---|---|
| `document_id` | `CHAR(36)` | UUID 主键 |
| `trip_id` | `CHAR(36)` | 所属旅行，外键 |
| `day_id` | `CHAR(36) NULL` | 可选关联日期 |
| `item_id` | `CHAR(36) NULL` | 可选关联行程项目 |
| `category` | `VARCHAR(32)` | hotel / flight / ticket / transport / restaurant / other |
| `title` | `VARCHAR(200)` | 资料标题，必填 |
| `event_start` / `event_end` | `DATETIME NULL` | 资料相关时间，按当地时间约定处理 |
| `address` | `VARCHAR(500) NULL` | 地址 |
| `url` | `VARCHAR(2048) NULL` | 外部链接 |
| `confirmation_code` | `VARCHAR(128) NULL` | 用户自行录入的确认号 |
| `notes` | `TEXT NULL` | 备注 |
| `created_at` / `updated_at` | `DATETIME(3)` | 创建/更新时间 |
| `version` | `INT` | 乐观并发版本 |

首期不存上传文件内容。`day_id`/`item_id` 可为空；若存在，必须属于同一个 Trip。对确认号等敏感字段的日志需脱敏。

### 4.6 用户归属与身份前置条件

现有会话层可生成匿名 `user_id`，但尚未形成稳定认证与授权机制。工作区若仅作为本机单用户原型，可先在服务端定义可替换的 `CurrentPrincipal` 接口；在开放部署或多用户使用前，必须有稳定身份，并在每个 Trip 查询/修改中检查所有权。

不应把随机 `session_id` 当作 Trip 所有权凭证。是否首期引入完整登录系统属于独立决策；未解决前，API 只适合受控本地开发环境。

---

## 5. API 设计

API 使用 JSON，统一资源根路径 `/api/trips`。所有列表和详情响应返回数据库持久化后的 canonical 数据。

### 5.1 Trips

#### `POST /api/trips`

请求：

```json
{
  "title": "成都周末",
  "destinations": ["成都"],
  "start_date": "2026-12-12",
  "end_date": "2026-12-14",
  "notes": "周五晚到"
}
```

响应：`201 Created`，返回 Trip，包括 `trip_id`、时间戳和 `version`。

#### `GET /api/trips`

返回当前用户可访问的旅行列表，默认按 `updated_at DESC` 排序。

#### `GET /api/trips/{trip_id}`

返回旅行详情，可选择嵌入 days/items/documents 概览；避免无界返回完整资料。

#### `PATCH /api/trips/{trip_id}`

部分更新 Trip。请求必须包含 `expected_version`；版本不匹配返回 `409 Conflict`。

#### `DELETE /api/trips/{trip_id}`

首期可采用事务内级联删除，或实现软删除。实施前统一一种语义；如果使用软删除，读取接口默认不返回归档项。

### 5.2 行程日与项目

- `POST /api/trips/{trip_id}/days`：创建日期/天序。
- `PATCH /api/trips/{trip_id}/days/{day_id}`：更新日期、顺序或备注。
- `DELETE /api/trips/{trip_id}/days/{day_id}`：删除日期及其项目，需 API 明确此级联行为。
- `POST /api/trips/{trip_id}/days/{day_id}/items`：创建行程项。
- `PATCH /api/trips/{trip_id}/items/{item_id}`：更新字段；改开始时间、清除时间或增加时间后，在事务内按 T/U 槽位 canonical 规则重排该日。旧 `sort_order` 字段只为兼容保留：无时间项目可借此插入任意合法槽位，定时项目仍不能在 T 槽内越过更早项目；固定航班携带旧 `sort_order` 返回 400，普通标题/时间编辑仍允许。
- `DELETE /api/trips/{trip_id}/items/{item_id}`：删除项目。
- `POST /api/trips/{trip_id}/items/{item_id}/move`：时间字段不变；源日和目标日分别按槽位模式规范化。定时项目按目标日 T 槽 `start_time` 排位，不沿用任意 `position` 越过 T 槽时间顺序；无时间项目可用 `position` 插入任意目标槽。固定航班返回 400 `validation_failed` 且日期、时间、顺序、版本不变。
- `POST /api/trips/{trip_id}/items/{item_id}/reorder`：与当前日相邻项目交换，请求为 `{"direction":"up|down","neighbor_item_id":"...","expected_version":N,"neighbor_expected_version":M}`。两项都有有效 `start_time` 时交换条目位置和开始时间槽；各项目保留自己的 `duration_min`，已有 `end_time` 按其开始时间的位移作当日 24 小时取模平移，实际 T 槽开始时刻序列保持升序。两个无时间项只交换 U 槽身份；一项定时、一项无时间（例如酒店）同样允许，只交换 T/U 槽位，不修改双方任何时间字段。当前项或相邻项为固定航班时返回 400 `validation_failed`；前端固定行隐藏上移/下移/移动，邻项按钮禁用。边界、非相邻、跨日项目被拒绝，任一版本过期返回 409，时间与顺序在单事务中更新或一起回滚；响应按新 `sort_order` 排列。该动作仍不拒绝与第三项重叠。

移动操作使用单一事务：验证归属、锁住来源和目标日、更新 `day_id`/`trip_id`、重排两日，提交后返回最新版本。创建、编辑、移动、删除与重排是全部 item 写入口；维护脚本只能调整 `sort_order`，不得越过这些规则写时间或内容。

artifact 保存同样是一个原子 bundle：先对全部日期/项目做 schema 校验与防御清洗，再在单事务中写 trip、days、items。无效或带时区的时间按无有效时间处理但不丢标题/内容；`start_time == end_time` 时只丢弃矛盾的 `end_time`，保留开始/展示时间。任何 schema 或中途数据库错误都回滚整个 trip，不留下待清理的半成品或可重试后重复的行程。

#### 5.2.1 跨城交通与到达日

最终合成时，跨城交通的 `time`/`start_time` 表示出发，`end_time` 表示到达；只有出发与到达时钟都有效且不相等时才写 `end_time`。仅有到达时间时，以到达时钟作为该条目在时间轴上的 `time`，`end_time` 必须为空，名称与描述仍显示“出发待定 → 到达”；无效格式降级显示待定，不能产出相等的起止时间。显示标题包含出发/到达城市和时钟。

航班日归属按以下优先级：同日航班为 `(date,dest)` 到达日 → `(date,origin)` 出发日 → 日期为空才允许 city-only → 同日期兜底。带日期的返程/跨城航班不得因出发城市曾出现在更早日期而回挂到旧行程。到达绝对分钟跨过 24:00 时，以 `date+1` 的 `(arrival_date,dest)` 作为到达日并保留条目真实出发/到达时钟；裁剪切点为到达时刻减 24 小时。若次日到达日不存在，优先放在出发日或同日期兜底，均不得误裁其它日期。到达时间优先取 route 返回的 `arr_time`，缺失时可由出发时间和 `duration_min` 推算；仍未知时写“到达待定”。只有真正匹配为到达日的日期才裁剪：早于到达的定时景点/餐食/市内活动优先无重叠地补排到后续同日城市日期，无容量则移除并重写来源日主题；到达未知时保守清理该日定时活动，只保留未定时项目和酒店/已确认交通。出发日或兜底日不裁剪。跨时区和国际航班暂不换算时区。

#### 5.2.2 存量顺序审计与回填

`scripts/audit_trip_order.py` 默认只读：扫描未归档行程的数据库原始 `sort_order`，输出乱序 trip/day 的当前/目标摘要。冲突报告区分 `arrival_conflicts`、`possible_departure_days`，并标出 `arrival_source=end_time|inferred_from_duration|unknown`、到达时钟及跨日偏移；数据库不保存 `day.city`，因此标题出发城市命中行程目的地时只列为“可能为出发日”提醒人工确认，不冒充确定到达异常。

只有显式 `--apply --backup <path>` 才在逐日行锁事务中重新计算，先以 `0600` 权限、独占创建 JSON 备份（路径已存在即拒绝覆盖），再只更新 `sort_order`；不改标题、时间、备注、日期或到达日内容，无差异时重复执行零写入且不生成空备份。相对路径按调用时工作目录解析，绝对路径原样使用。恢复使用 `--restore <backup.json>`：先校验备份中的 day/trip/item 集合与数据库完全一致、sort_order 合法且唯一，再在事务内先临时平移避开唯一键、按 `item_id+day_id+trip_id` 写回每个原始 sort_order；集合变化时拒绝旧备份覆盖，重复恢复幂等。操作顺序固定为“dry-run 预览 → owner 确认并选择全新备份路径 → apply → 再次 dry-run → 用真实行程人工抽查”；如需回滚再执行 restore。不得对生产数据直接运行未审阅的 apply。

### 5.3 旅行资料

- `GET /api/trips/{trip_id}/documents`：按分类/日期筛选资料。
- `POST /api/trips/{trip_id}/documents`：创建资料条目。
- `GET /api/trips/{trip_id}/documents/{document_id}`：查看资料。
- `PATCH /api/trips/{trip_id}/documents/{document_id}`：编辑资料，使用 `expected_version`。
- `DELETE /api/trips/{trip_id}/documents/{document_id}`：删除资料。

### 5.4 错误格式

统一错误响应：

```json
{
  "error": {
    "code": "version_conflict",
    "message": "该旅行已被更新，请刷新后重试",
    "details": {}
  }
}
```

推荐状态码：`400` 输入/业务校验失败、`404` 资源不存在或不可访问、`409` 版本冲突、`422` Schema 校验失败、`500` 未预期服务错误。不要把 SQL 或堆栈信息发给客户端。

---

## 6. 后端模块组织建议

```text
src/
├── api.py                         # FastAPI app 与 router 注册
├── trips/
│   ├── schemas.py                 # Trip/Day/Item/Document API schema
│   ├── router.py                  # HTTP 路由
│   ├── service.py                 # 事务与领域校验
│   ├── store.py                   # MySQL SQL 与行映射
│   └── models.py                  # 持久化领域模型（如确有必要）
└── memory/                        # 既有对话记忆子系统，与工作区数据分开
```

可以根据代码规模合并文件，但 HTTP、业务规则与 SQL 责任应可区分。数据库连接池应复用服务级实例并在应用生命周期关闭；不要为每个请求重复创建 MySQL pool。

### 输入校验

- `title` 去除首尾空白且非空。
- `end_date >= start_date`（两者都提供时）。
- 坐标纬度在 `[-90, 90]`，经度在 `[-180, 180]`，且成对提供。
- 时间字段使用明确格式，开始时间不得晚于结束时间（两者都提供时）。
- `item_type`、`category` 使用枚举或受控字符串集合。
- URL 长度和格式校验；允许为空。
- 所有子资源操作均检查 URL 中的 Trip 与资源实际归属一致。

---

## 7. 数据库迁移与运行

当前 `scripts/init.sql` 用作 MySQL 容器初始化脚本；Docker 的初始化脚本通常只对空数据卷执行。因此后续修改不能只依赖改写 `init.sql` 来更新已经运行的数据库。

建议：

1. 增加带序号的 schema migration 文件，例如 `scripts/migrations/001_create_trip_workspace.sql`。
2. 增加 schema 版本表或明确的 migration runner，确保迁移可重复识别。
3. 更新 `scripts/init.sql`，让新建数据库能直接得到最新 schema。
4. 迁移应采用 `utf8mb4`，设置主键、外键、查询索引和合理删除策略。
5. 关键查询索引包括 `(trip_id, day_index)`、`(day_id, sort_order)`、`(trip_id, category)`。
6. 对迁移失败和回滚策略作说明；破坏性迁移不自动删除用户数据。

首期表至少包含 trips、itinerary_days、itinerary_items、travel_documents。既有 `travel_history` 不直接视为完整 Trip 表，也不假设已有会话行程可自动恢复为正式旅行。

---

## 8. 前端技术结构建议

新增以 `trip_id` 为上下文的页面，而非把持久化资料仅挂在聊天组件状态上。

```text
frontend/src/
├── api/
│   └── trips.ts                   # Trip/Day/Item/Document HTTP client
├── types/
│   └── trip.ts                    # 持久化工作区 DTO
├── views/
│   ├── TripListView.vue
│   └── TripDetailView.vue
└── components/
    ├── itinerary/                 # 行程编辑、日期、项目组件
    ├── documents/                 # 资料夹组件
    └── map/                       # 复用现有地图组件
```

前端行为：

- 进入详情页按 `trip_id` 拉取 Trip、行程和资料。
- 编辑操作调用 API，成功后以服务端响应更新状态。
- 失败时保留用户输入并提示重试，避免静默丢失。
- 对排序/移动可先乐观更新 UI；API 失败则回滚或重新拉取。
- 导出和地图从同一份 Trip DTO 派生，不单独维护另一套行程模型。
- 聊天会话与 Trip 资源 ID 是不同概念，路由和状态不可混用。

---

## 9. 从当前应用演进

1. **保留现有生成响应模型**：`Itinerary` 可继续作为当前规划流程的返回格式，不直接把它当数据库 schema。
2. **建立 Trip 领域模型**：Trip、Day、Item 和 Document 拥有稳定主键及外键关系。
3. **增加显式保存入口**：工作区数据只能通过 Trip API 创建和修改；生成式响应与持久化工作区暂保持不同生命周期。
4. **适配现有视图**：行程卡片/map/export 逐步接受由 Trip API 返回的 DTO。
5. **会话状态不迁移为主数据**：Redis 对话和进程内 `ChatSession.itinerary` 继续作为会话能力，不作为 Trip 数据来源。
6. **旧数据处理**：如果需要把已有某次生成结果保存为 Trip，作为后续单独的显式导入功能设计；不得把随机会话记录静默转换为正式旅行。

---

## 10. 实施阶段与技术验收

> 状态说明（2026-11-06）：Workspace 1–3 的**后端**已完成并验证。前端尚未接入
> ——前端正在重新设计，本轮按要求"不动前端，先把后端与接口做好"。
> 因此带"前端/视图"字样的条目仍未勾选。

### Workspace 1：Schema、迁移和 Trip CRUD

- [x] 增加 schema migrations 和 trips 表。
- [x] 建立可复用 MySQL pool 生命周期。
- [x] 实现 Trip Store、Service、Router 和 Pydantic Schema。
- [x] 定义当前部署形态的身份/所有权边界。

**验收：** API 可创建、列出、读取、更新、删除/归档 Trip；数据经过服务重启仍然存在；无权资源按统一错误格式返回。

> 实现：`scripts/migrations/000_ensure_users.sql`、`001_create_trip_workspace.sql`；
> `src/trips/{migrate,schemas,errors,store,db,service,router}.py`；
> 生命周期接在 `src/api.py` 的 `_lifespan`。
> 验证：`tests/test_trip_service.py`（含"关池再建池，数据仍在"）、
> `tests/test_trip_api_contract.py`、`tests/test_trip_migrate.py`。

### Workspace 2：日期和行程项目

- [x] 增加 days/items migration、Store 和 API。
- [x] 实现添加、编辑、删除、排序和跨日期移动。
- [x] 以事务保证移动和排序数据一致。
- [ ] 增加 Trip DTO 和前端行程编辑页面。 ← 前端待接（本轮不动前端）

**验收：** 同一 Trip 的日期和项目顺序稳定；移动失败不产生半完成状态；刷新后顺序一致。

### Workspace 3：旅行资料夹

- [x] 增加 travel_documents 表和索引。
- [x] 实现资料 CRUD 和按 Trip/category 查询。
- [x] 校验可选 Day/Item 关联的 Trip 归属。
- [ ] 增加资料列表/详情/编辑视图。 ← 前端待接（本轮不动前端）

**验收：** 资料可以独立归属 Trip，也可以安全关联同一 Trip 下的日期或行程项；CRUD 后持久化正确。

### Workspace 4：现有展示能力接入工作区数据

- [ ] 地图从 Trip API 数据构建标记。
- [ ] Markdown/打印导出从 Trip API 数据生成。
- [ ] 完善加载、空状态、错误、并发冲突和删除确认。

**验收：** 行程编辑、地图展示和导出体现同一份最新持久化数据。

---

## 11. 技术验证策略

实现阶段需要增加以下自动验证；此处为技术方案要求，不代表本文创建时已运行或已有相应用例：

- Store 层：SQL 参数化、行映射、CRUD、外键和版本更新。
- Service 层：日期范围、Trip 子资源归属、项目排序/移动事务。
- API 层：状态码、错误 schema、请求响应 schema、无权资源访问。
- 前端：保存成功/失败反馈、刷新后重新加载、冲突后恢复。
- 集成：使用隔离测试数据库验证 migration 和事务行为。
- 手工流程：创建 Trip、编辑行程、添加资料、刷新页面、地图查看、导出。

数据库集成验证不得依赖开发者当前 MySQL 数据；应使用专用测试 schema 或容器。

---

## 12. 已知风险与处理

| 风险 | 处理方式 |
|---|---|
| Redis/进程内 Session 被误当持久旅行数据 | 工作区的 Trip 数据只读写 MySQL。 |
| MySQL 连接池每次请求重复创建 | FastAPI lifespan 创建和关闭应用级 Store/Pool。 |
| 已存在数据库卷不执行更新后的 init SQL | 使用版本化 migration；init SQL 仅负责新库初始结构。 |
| 旅行、日期、项目之间产生跨 Trip 错误关联 | Service 校验归属，并使用外键/事务保护。 |
| 并发编辑覆盖更新 | 写请求带 `expected_version`，冲突返回 409。 |
| 地图/行程/导出各自保存内容 | 统一从 Trip API DTO 派生视图。 |
| 用户身份模型尚未确定 | 先抽象 principal；受控本地原型可简化，公开部署前必须实施所有权校验。 |
| 资料字段含订单确认码 | 响应仅返回必要字段，日志脱敏；访问控制在部署前完成。 |

---

## 13. 技术决策记录

| 日期 | 决策 | 状态 |
|---|---|---|
| 2026-11-03 | Trip、行程和资料采用独立的持久化领域对象，不复用 Redis 会话作为主存储。 | 本设计采用 |
| 2026-11-03 | 首期沿用项目已有 MySQL 基础设施扩展旅行表。 | 本设计建议，实施前需核对部署/身份需求 |
| 2026-11-03 | 生成响应模型与持久化工作区模型分开管理。 | 本设计采用 |
| 2026-11-03 | API 写操作支持版本检查，跨日期移动使用事务。 | 本设计采用 |
| 2026-11-03 | AI/Agent 的读写协议和建议审批不在本文范围。 | 明确排除 |

---

## 14. 变更记录

```text
### YYYY-MM-DD — 简短主题
- 技术变更：
- Schema/API 影响：
- 验收结果：
- 后续事项：
```

### 2026-11-03 — 建立核心旅行工作区技术设计

- 技术变更：定义 Trip/Day/Item/Document 持久化模型、API 资源边界、MySQL migration 和前端演进方式。
- Schema/API 影响：提出新增 trips、itinerary_days、itinerary_items、travel_documents 及对应 CRUD API；尚未实现。
- 验收结果：完成基于当前代码的技术设计初稿；未改动应用代码，未运行测试。
- 后续事项：实现前确认身份/所有权策略、删除级联行为、日期/时区规则和 API schema。

### 2026-11-06 — Workspace 1–3 后端实现与验收

- 技术变更：实现 Trip/Day/Item/Document 的完整后端（迁移执行器、Store、Service、
  Router、Pydantic Schema），生命周期挂在 FastAPI `lifespan` 上。前端**未改动**
  （前端正在重新设计），接口按 §5 就绪。
- Schema/API 影响：新增 `/api/trips` 及 days/items/documents 子路由（见 router.py）。
  `expected_version` 在 PATCH 走请求体、在 DELETE 走 query（DELETE 带 body 会被
  部分代理丢弃）。错误统一为 `{"error":{code,message,details}}`。
- 验收结果：`630 passed, 3 skipped`（全量）。本轮实测发现并修复 4 个缺陷：
  1. **行映射把"无行"变成空字典**（`dict(row) if row is not None else {}`），
     导致所有 `if row is None: raise NotFound` 永不成立——不存在的旅行、别人的
     旅行都返回一个空对象而非 404。**越权读因此不报错**，是安全相关缺陷。
  2. **读路径不结束事务**：池不会替调用方回滚，于是归还的连接带着
     `SHARED_READ` 元数据锁回到池里，**阻塞后续 DDL/TRUNCATE**。表现为测试进程
     静默挂死（`lock_wait_timeout` 默认约一年，元数据锁等待不受
     `innodb_lock_wait_timeout` 约束）。已在测试夹具里显式调小该超时，
     把"挂死"换成"10 秒后报错"。
  3. **JSON 列未解码**：`destinations` 读回来是字符串 `'["东京"]'` 而非数组。
  4. **序号上界依赖一条并不存在的限制**：注释声称 schema 限制了
     `sort_order <= 1_000_000`，实际没有；且天的平移量原本复用 item 的
     2_000_000，会顶破 `SMALLINT UNSIGNED`。现落到 `schemas.MAX_*` 并由
     `test_index_bounds_stay_below_the_shift` 与迁移里的列宽互相对账。
- 后续事项：前端接入（Workspace 4 与 §10 中带"视图/页面"的条目）；
  身份模型落地前 `get_principal` 仍是占位（见 §12 最后两行风险）。
