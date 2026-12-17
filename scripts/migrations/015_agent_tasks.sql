CREATE TABLE IF NOT EXISTS agent_tasks (
  task_id CHAR(36) NOT NULL,
  conversation_id CHAR(36) NOT NULL,
  user_id VARCHAR(128) NOT NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'SUSPENDED',
  origin_turn_index INT NOT NULL,
  origin_text MEDIUMTEXT NOT NULL,
  inserted_turn_index INT NULL,
  planner JSON NULL,
  resume_count INT NOT NULL DEFAULT 0,
  max_resume_count INT NOT NULL DEFAULT 3,
  version INT NOT NULL DEFAULT 1,
  idempotency_key VARCHAR(128) NOT NULL,
  suspend_deadline DATETIME(3) NOT NULL,
  created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3)
    ON UPDATE CURRENT_TIMESTAMP(3),
  PRIMARY KEY (task_id),
  UNIQUE KEY uq_agent_tasks_conversation_idempotency
    (conversation_id, idempotency_key),
  KEY idx_agent_tasks_conversation_status
    (conversation_id, user_id, status, suspend_deadline),
  CONSTRAINT fk_agent_tasks_conversation
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
