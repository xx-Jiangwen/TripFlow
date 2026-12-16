-- Slice 6: categories the user asked the host to stop recording.

CREATE TABLE IF NOT EXISTS memory_suppressions (
  user_id VARCHAR(128) NOT NULL,
  category VARCHAR(32) NOT NULL,
  created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  PRIMARY KEY (user_id, category)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
