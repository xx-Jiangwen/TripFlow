# 路线提问体验：日期选择、偏好与攻略依据、卡片贴输入框

> For: Codex. Author: Claude (plan). Date: 2026-12-21.
> 共 3 部分，按 1→2→3 的顺序做。每部分单独验收，做完不要继续下一部分。

## 背景

用户实测了多城市路线比价（`f491896`，已在 main），提出四点：

1. 日期这类固定格式的输入要有选择器（下拉选年/月/日）；用户没说玩几天时，让用户选出发日期和返程日期来确定时长。
2. 每城天数现在的依据只是「均分」，希望先问旅游偏好，再结合攻略给建议。
3. 提问卡片要依附在输入框上方，不放在 Agent 的回答里。
4. 模型 403 是免费额度用完（已确认，`deepseek-v4.1-flash` 返回 `Free quota exhausted`）。这与本方案无关，不要改 `config/models.yaml`。

## 通用约束

- 只在当前 worktree `/Users/xiaoxin/orca/workspaces/TripFlow/插件工具开发`（分支 `xx-Jiangwen/插件工具开发`，起点 `f491896`）工作。不碰主检出和其他 worktree。共享的 stash 栈不要动，不要用裸 `git stash`。
- 不提交、不暂存、不推送。改完留在工作区等复审。之后如果被要求提交，提交信息和 PR 正文不能带任何署名行。
- 不改 `config/models.yaml`、`.env`；不打印密钥。不要启动、停止或重启共享服务（9200 的 ES、8000 的后端、5173 的前端、MySQL、Redis）。
- `data/xhs_travel_dataset` 是指向主检出数据集的软链，测试依赖它（34 城）。不要删、不要改。
- 后端测试在 worktree 根目录跑：`/Users/xiaoxin/Developer/TripFlow/.venv/bin/python -m pytest`。
- 涉及 MySQL 的测试只用测试库（先把 `TRIPFLOW_MYSQL_DSN` 设为测试库 DSN），只清自己建的数据。
- 前端：Node 在 `~/.local/node/bin`，先 `export PATH="$HOME/.local/node/bin:$PATH"`，再在 `frontend/` 里跑 `npm test` 和 `npx vue-tsc --noEmit && npx vite build`。
- 本 worktree 没有 `.env`，没有真实模型、没有天翼 Key。所有自动测试用假宿主或脚本化 LLM，不要对真实接口发请求。
- 不要顺手重构无关代码，不改与本次无关的提示词措辞。
- 每条新约束都要有代码校验和测试，不能只写在提示词或工具描述里。失败、缺数据要报出来，不能沉默。

## 现状（已核对）

- 提问链路：`outcome.extra["need_input"] = {question, options, field}` → `run_tool_calls` 发 `need_input` 事件 → `src/agent/router.py` 落库 `pending_need_input`（`topic_id/slot/question/options`）→ 会话详情接口带回 → 前端 store 生成 `kind: 'need_input'` 的 feed 项。
- 前端：`src/components/chat/MessageList.vue` 在消息流里渲染 `DecisionCard`（`need_input` 和 `confirm` 两种）；`src/App.vue` 的 `answerNeedInput` / `dismissNeedInput` 负责提交和关闭；输入框是 `src/components/shell/Composer.vue`（`.composer-shell > .composer > .composer-box`），`App.vue` 里有两处 `<Composer>`（首页和会话页）。
- `DecisionCard.vue` 的 props：`question`、`options`（`{value,label,description}`）、`recommendedIndex`、`freeText`、`placeholder`、`detail`、`submitLabel`；选项字符串按第一个全角竖线 `｜` 拆成标题和说明；输入框里有字时优先提交输入框的内容。
- 路线提问在 `src/agent/route_plan.py` 的 `next_question`（顺序：origin → destinations → too_many → days_total → too_few_days → start_date → days_per_city → days_mismatch）和 `parse_answer`；`RouteDraft` 已有 `pending`、`pending_leg`、`pending_legs`、`pending_hotel_keys` 等字段。
- 分配方案 `propose_splits` 是纯算术：均分，余数给最后一城 / 第一城 / 从第一城起各加 1。没有任何攻略或偏好依据。
- 攻略数据：每城固定 5 篇笔记，`标题` 列为空，`话题标签` 里混有地名（如南京的明孝陵、音乐台、玄武湖、总统府；杭州的西湖、灵隐寺）。`search_guides(city)` 返回 `{markdown, guides: [{title, author, likes, tags, snippet, url, …}], snapshot_date}`。
- `parse_date_value(text, reference)`（`src/agent/resolver.py`）能解析 ISO 日期、`X月Y日`、`明天` 等；路线宿主识别在 `src/agent/route_intent.py` 的 `parse_request`。

## 第 1 部分：提问卡片贴输入框 + 日期选择器

### 1.1 后端

- `need_input` 的数据增加 `input_type`（`"text"` | `"date"` | `"date_range"`，缺省 `"text"`），日期类再带 `min`、`max`（ISO 日期，`min` = 宿主当天，`max` = 当天 + 365 天）。`router.py` 落库和会话详情都要带上这三个字段；`AgentRunner` 里其他 `need_input` 的产生点不带时按 `"text"` 处理。
- 路线提问里 `start_date`、`end_date`、`date_range` 三种问题的 `input_type` 分别是 `date`、`date`、`date_range`（第 2 部分实现这三种问题）。

### 1.2 前端

- `DecisionCard.vue` 新增 `inputType`、`min`、`max`：
  - `text`：现状不变（选项 + 自由输入）。
  - `date`：渲染一个 `<input type="date">`（`min` / `max` 生效），不显示自由输入框；选了日期才能提交，提交值是 `YYYY-MM-DD`。
  - `date_range`：渲染「出发」「返程」两个 `<input type="date">`；返程不早于出发才能提交，提交值是 `YYYY-MM-DD 至 YYYY-MM-DD`。
- 提问卡片从消息流移到输入框上方：`MessageList.vue` 不再渲染 `need_input` 卡片（`confirm` 卡片留在消息流里）；`Composer.vue` 新增 `question` prop（没有则不渲染）和 `answer`、`dismiss` 事件，在 `.composer` 内、`.composer-box` 之上渲染 `DecisionCard`。样式上卡片和输入框连成一体（同一列宽、贴住输入框上沿、没有悬空间距），窄屏不横向溢出。
- `App.vue` 两处 `<Composer>` 都传入当前待答问题（store 里 `kind: 'need_input'` 的那一项，含 `inputType/min/max`），并接到现有的 `answerNeedInput` / `dismissNeedInput`。
- 刷新页面后会话详情带回的 `pending_need_input` 同样带 `input_type`，卡片恢复成对应的输入方式。

### 1.3 测试与验收

- 前端：三种 `inputType` 的渲染与提交值；`min`/`max` 生效；返程早于出发不能提交；卡片在 Composer 内、消息流里不再出现；`confirm` 卡片仍在消息流；刷新后恢复。
- 后端：`need_input` 事件和 `pending_need_input` 带 `input_type/min/max`；不带时默认 `text`。
- `npm test`、`vue-tsc --noEmit`、`vite build` 通过；后端全量通过。

## 第 2 部分：出发日期与返程日期

### 2.1 改法

- `RouteDraft` 增加 `end_date: date | None`。
- `next_question` 的日期部分改成：
  - 有出发日期、有总天数 → 继续往后（`too_few_days` → `days_per_city` → `days_mismatch`）。
  - 缺出发日期、有总天数 → `start_date`（`input_type: date`）：「哪天出发？」
  - 缺出发日期、缺总天数 → `date_range`（`input_type: date_range`）：「哪天出发、哪天返程？」
  - 有出发日期、缺总天数 → `end_date`（`input_type: date`）：「哪天返程？」
  - 不再主动问 `days_total`（「一共玩几天？」）。`parse_answer` 保留对 `days_total` 的解析以兼容旧草稿和既有测试。
- `parse_answer`：
  - `start_date`：同现状（`parse_date_value`，不早于今天）。
  - `end_date`：`parse_date_value`；必须不早于出发日期，且 `(end − start).days + 1` 在 `len(destinations)`–30 之间，否则返回 None（宿主会再问一次，问题里写明原因）。
  - `date_range`：从文本里按出现顺序取出两个日期（ISO 或 `X月Y日`），第一个是出发、第二个是返程；校验同上。
  - 回答 `end_date` / `date_range` 时同时写 `end_date` 和 `days_total`。
- 问题文案带上校验原因：返程早于出发 → 「返程日期不能早于出发日期」；超过 30 天 → 「从 X 到 Y 是 N 天，超过了 30 天，请缩短」；不够每城 1 天 → 走 `too_few_days`。
- `route_intent.parse_request`：首句里出现两个日期时（`parse_date_pair`），出发取第一个、返程取第二个，并算出 `days_total`；只出现一个日期时仍按出发日期处理。`parse_date_pair` 放在 `route_plan.py`：按位置顺序找 ISO 和 `X月Y日` 两种写法；没有年份的日期取「不早于今天」的最小年份。
- 卡片数据 `request` 里增加 `end_date`。

### 2.2 测试与验收

- `tests/test_route_plan.py`：四种日期状态各问什么；`end_date` / `date_range` 的解析与三种校验失败；`parse_date_pair`（ISO、中文日期、跨年、只有一个日期）。
- `tests/test_route_intent.py`：首句带两个日期时解析出出发、返程和总天数。
- `tests/test_route_resume.py`：从「从成都出发，想去杭州、南京、上海玩一下」开始，依次问日期区间 → 偏好（第 3 部分）→ 每城天数 → 出卡；「10 天假期」只问出发日期。
- 后端全量通过。

## 第 3 部分：先问偏好，再结合攻略建议每城天数

### 3.1 改法

- `RouteDraft` 增加 `preferences: str | None`。
- `next_question` 在 `days_per_city` 之前多问一次 `preferences`（`input_type: text`，带选项，`preferences` 为空时才问）：「这次更想怎么玩？」，选项（`标签｜说明`）：
  - 「经典景点｜第一次去，标志性景点都想看」
  - 「美食优先｜吃和逛并重」
  - 「轻松慢游｜少赶路，多留白」
  - 「人文历史｜博物馆、古迹、老街」
  - 「自然风光｜山水、公园、徒步」
  - 「拍照出片｜机位、观景、夜景」
  自由输入也接受。`parse_answer` 的 `preferences`：非空文本即可；选了选项时只保留 `｜` 前面的标签。
- `route_intent.parse_request`：首句里出现偏好关键词（轻松、慢游、慢一点、不赶、特种兵、美食、吃、拍照、出片、人文、历史、博物馆、自然、山水、亲子、带娃、父母、老人）时，`preferences` 存用户原话（去首尾空白，截到 200 字），不再问这个问题。
- 新模块 `src/agent/route_split.py`：`async def suggest_split(draft, guide_rows, llm) -> tuple[list[int], list[str]] | None`。
  - 提示词只给：城市（按 `destinations` 顺序）、总天数、偏好、每个城市的攻略线索（`search_guides` 返回的 `tags` 和 `snippet`，每城截到 300 字；没有攻略就写「暂无采集攻略」）。要求只输出 JSON：`{"days": [整数…], "reasons": ["不超过 30 字的理由"…]}`，`days` 与城市一一对应、每项 ≥ 1、和等于总天数。
  - 调用方式：非流式、`disable_thinking=True`、`response_format={"type": "json_object"}`、30 秒超时（实测 `MiniMax-M2.5` 关不掉思考，这类调用约 13 秒；12 秒会超时）。
  - 解析模型输出用 `src/agents/json_utils.py` 的 `extract_json`（它会去掉 ```` ```json ```` 围栏；实测 `glm-5-2-260617` 和 `MiniMax-M2.5` 在 `json_object` 模式下都返回带围栏的 JSON，直接 `json.loads` 会失败）。
  - 校验（全部在代码里）：`days` 是整数列表（不是布尔、不是字符串）、长度等于城市数、每项 ≥ 1、和等于总天数；`reasons` 补齐到城市数、每条去首尾空白并截到 40 字。任何一项不满足、抛异常或超时，都返回 None。
- `_run_route_planner` 在生成 `days_per_city` 问题时：先查各目的地攻略（工具不可用就跳过），再调 `suggest_split`：
  - 有建议 → 第一个选项是建议方案，格式「北京 4 天 · 上海 2 天 · 南京 4 天｜南京：…；北京：…」（理由之间用「；」，整体截到 80 字），后面跟与它不同的均分方案（现有 `propose_splits` 里去掉重复）。
  - 没有建议（模型不可用、超时、输出不合法）→ 选项就是现有的均分方案，第一个的说明写「均分，未参考攻略」。
  - 其他问题类型不调模型。
- 用户仍然可以选均分方案或直接输入自己的分配。模型建议只是选项，不写进草稿；用户选定后草稿只存 `days_per_city`。
- 卡片数据 `request` 里增加 `preferences`（没有则为 null）。

### 3.2 测试与验收

- `tests/test_route_split.py`：合法输出 → 返回建议；和不等、长度不对、含字符串或布尔、抛异常、超时 → 返回 None；理由截断。
- `tests/test_route_plan.py`：偏好问题的选项和 `parse_answer`；有偏好时不再问。
- `tests/test_route_delegate.py` / `tests/test_route_resume.py`：脚本化 LLM 返回合法建议 → 第一个选项是建议方案且带理由；返回非法内容或抛异常 → 回到均分方案且说明写「均分，未参考攻略」；其他问题类型没有 LLM 调用。
- 后端全量通过；既有测试的失败集合与改动前一致。

## 不做

- 不改模型配置；不做「选这条」按钮、保存到工作区、逐日行程；不做 4 个及以上目的地；不把偏好用于分配以外的地方。
