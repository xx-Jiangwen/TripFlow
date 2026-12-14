-- One privacy-bounded observability row per accepted agent turn.
--
-- This table deliberately stores only names, statuses, durations, counts and
-- token totals. It must never contain prompts, message content, tool arguments
-- or credential values. Conversation history is independently deletable, so
-- conversation_id is intentionally not a foreign key; trace lifetime follows
-- the user.

CREATE TABLE IF NOT EXISTS agent_turn_traces (
  id BIGINT NOT NULL AUTO_INCREMENT,
  user_id VARCHAR(128) NOT NULL,
  conversation_id CHAR(36) NULL,
  turn_index INT NULL,
  request_kind VARCHAR(16) NOT NULL,
  started_at DATETIME(3) NOT NULL,
  duration_ms INT NOT NULL,
  first_token_ms INT NULL,
  outcome VARCHAR(24) NOT NULL,
  error_code VARCHAR(64) NULL,
  llm_calls INT NOT NULL DEFAULT 0,
  prompt_tokens BIGINT NULL,
  completion_tokens BIGINT NULL,
  total_tokens BIGINT NULL,
  tool_calls INT NOT NULL DEFAULT 0,
  tool_failures INT NOT NULL DEFAULT 0,
  models JSON NOT NULL,
  spans JSON NOT NULL,
  PRIMARY KEY (id),
  KEY idx_turn_traces_user_started (user_id, started_at),
  KEY idx_turn_traces_conversation_turn (conversation_id, turn_index),
  CONSTRAINT fk_turn_traces_user
    FOREIGN KEY (user_id) REFERENCES users(user_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
