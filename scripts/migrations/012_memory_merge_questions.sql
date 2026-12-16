-- Slice 5: semantic merge questions for already-existing memory pairs.

CREATE TABLE IF NOT EXISTS memory_merge_questions (
  id CHAR(36) NOT NULL,
  user_id VARCHAR(128) NOT NULL,
  kind VARCHAR(16) NOT NULL,
  item_a CHAR(36) NOT NULL,
  item_b CHAR(36) NOT NULL,
  question TEXT NOT NULL,
  options JSON NOT NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'open',
  asked_at DATETIME(3) NULL,
  created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (id),
  UNIQUE KEY uq_memory_merge_pair (user_id, item_a, item_b),
  KEY idx_memory_merge_pending (user_id, status, asked_at, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
