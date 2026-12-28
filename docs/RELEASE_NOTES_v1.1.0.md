# TripFlow v1.1.0 发布说明

版本号不在本文件对应的开发提交中修改，留给合并后的 release commit。

## 语义状态机与语义偏好写链

- 自然语言回合统一由 semantic resolver 生成 `SemanticTurnPlan`，宿主边界校验后
  经确定性 reducer 应用状态；每轮只有这一次语义解析模型调用。
- 长期偏好写链是 `SemanticTurnPlan.preference_candidates` →
  `MemoryStore.apply_semantic_preferences`：宿主校验封闭结构、证据原话与作用域，
  在一个事务内按 canonical key 去重并执行 `decide_write` 决策表。
- **移除对话写链的 `llm_relation` 二次模型调用**：`apply_semantic_preferences`
  不再调用 `classify_relations_with_llm`，即使 `memory.semantic.llm_relation=true`
  或调用方传入 `llm`，也不会产生 `purpose=memory_relation` 等关系分类请求。
  近邻但规范值不同的候选按确定性规则处理：同极性相似度达到 `same` 时按 row 6
  问「是同一个意思吗」并新建候选，其余按 `compatible` 直接新建、两条都留，不会
  静默覆盖已确认 `active`；明确纠错只归档目标旧项。近似候选由维护任务
  （`src/memory/merge.py` / `src/memory/maintenance.py` 的语义合并）在后续发现，
  在 `llm_relation` 开启且配置 LLM 时调用关系分类器并写入
  `memory_merge_questions` 再询问。
- `classify_relations_with_llm`、旧 `llm_parse`/2B 录制评测与配置保留为维护任务和
  历史兼容面，不再参与运行时对话写链。

## 附带改动（随 v1.1 保留）

- `src/lifecycle.py`：数据库 naive DATETIME（`archived_at`、`updated_at`）按 UTC
  解释并转换为 `Asia/Shanghai` 日历日，再计算归档日、手动结束日与 180 天不活跃
  日期边界；回归测试 `tests/test_lifecycle_timezone.py`。影响归档/手动结束/180 天
  不活跃的判断，避免 UTC 日期在本地午夜附近提前一天。
- `frontend/package.json`：Vitest 测试命令增加 `--maxWorkers=2`，仅限制前端测试
  并发，不改变产品代码或生产构建。
