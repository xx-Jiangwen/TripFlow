# TripFlow Agent 离线评估报告

> 模式：offline-scripted-llm（固定模型输出、固定工具数据、无网络）。
> 本报告衡量**结构、路由、检索可追溯性与确定性约束**；
> 生成质量必须在 live 模式下用真实模型评估，二者不可互相替代。

## 总览

- 场景数：4，通过：2（通过率 50%）
- 校验通过率（按场景真值）：75%
- 阶段识别准确率：100%（仅统计显式声明 expected_stage 的场景）
- 锁定项识别率：100%（按 kind 比对）
- 修订收敛：1/2（50%，仅统计触发过修订的场景）
- 平均耗时：0.386s
- 模型调用总数：15
- 检索并行验证：100% 的场景观测到分支窗口重叠（直接证据，非从耗时反推）
- 按阶段跳过的检索分支：6 个次

## 逐场景结果

```
场景                              | 阶段       | 识别          | 锁定召回  | 天数  | 花费/预算         | 景点 | 攻略命中 | 校验   | 修订 | 检索                | 耗时s   | LLM | 结果  
--------------------------------+----------+-------------+-------+-----+---------------+----+------+------+----+-------------------+-------+-----+-----
booked-tokyo-3d                 | booked   | booked      | 1.000 | 3→3 | 585.000/-     | 8  | 2/5  | FAIL | 2  | 0.38/0.38 -2跳(4支) | 0.412 | 5   | FAIL
booked-tokyo-locked-planner     | booked   | booked      | 1.000 | 3→3 | 745.000/-     | 8  | 2/5  | PASS | 0  | 0.36/0.36 -2跳(4支) | 0.364 | 3   | PASS
booked-tokyo-revision-converges | booked   | booked      | 1.000 | 3→3 | 765.000/-     | 8  | 2/5  | PASS | 1  | 0.34/0.34 -2跳(4支) | 0.353 | 4   | PASS
unbooked-chengdu-4d             | unbooked | researching | -     | 4→4 | 3375.000/6000 | 0  | 0/5  | PASS | 0  | 0.41/0.41(4支)     | 0.415 | 3   | FAIL
```

## 失败与问题明细

### booked-tokyo-3d (FAIL)
- 校验失败: locked_item_dropped
- 校验失败(真值口径): locked_item_dropped×1
- 校验问题(按场景真值): locked_item_dropped×1
- 首轮校验问题: locked_kind_missing×1
- 检索分支: search_flights=skipped(0) 阶段判定无需检索; search_hotels=skipped(0) 阶段判定无需检索; rag=ok(5); search_attractions=ok(8)
- 攻略来源: 东京攻略.md, 大阪攻略.md
- 行程来源分布: confirmed=3, rag=3, search=5

### booked-tokyo-revision-converges (PASS)
- 首轮校验问题: locked_kind_missing×1
- 检索分支: search_flights=skipped(0) 阶段判定无需检索; search_hotels=skipped(0) 阶段判定无需检索; rag=ok(5); search_attractions=ok(8)
- 攻略来源: 东京攻略.md, 大阪攻略.md
- 行程来源分布: confirmed=4, rag=3, search=5

### unbooked-chengdu-4d (FAIL)
- requires[flights] 为空
- requires[hotels] 为空
- requires[attractions] 为空
- 检索分支: rag=ok(5); search_attractions=empty(0); search_flights=empty(0); search_hotels=empty(0)
- 攻略来源: 东京攻略.md, 大阪攻略.md
- 行程来源分布: llm=3, rag=1, search=9
