-- 第 1 步（宿主 + 主 Agent 闭环）会话持久化补全。
-- 003/004 已在开发库与测试库执行过，因此不改写它们，只在此追加。
--
-- conversation_messages：一轮（turn_index）内多行按 seq 排序：
--   seq 0 = user 原文；之后依次是 assistant（文本 + tool_calls）与 tool（每次调用一行，
--   content 为给模型的摘要，tool_calls 存 {call_id,name,args,status,artifact_id,duration_ms}）。
--   唯一键同时防止同一会话的两个并发请求写出相同的轮次号。
-- conversations：pending_confirm / pending_need_input 预留给第 2 步（设计稿 §8.2）。
-- artifacts：随会话级联删除；id 由宿主生成（全局唯一），不再复用模型给的 call id。

ALTER TABLE conversations
  ADD COLUMN title VARCHAR(200) NULL,
  ADD COLUMN updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  ADD COLUMN pending_confirm JSON NULL,
  ADD COLUMN pending_need_input JSON NULL;

ALTER TABLE conversation_messages
  ADD COLUMN seq INT NOT NULL DEFAULT 0 AFTER turn_index,
  ADD UNIQUE KEY uq_messages_turn_seq (conversation_id, turn_index, seq),
  ADD KEY idx_messages_owner (user_id, conversation_id);

ALTER TABLE artifacts
  ADD COLUMN turn_index INT NULL AFTER user_id,
  ADD COLUMN tool_call_id VARCHAR(128) NULL AFTER turn_index,
  ADD COLUMN title VARCHAR(255) NOT NULL DEFAULT '' AFTER renderer,
  ADD CONSTRAINT fk_artifacts_conversation FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE;
