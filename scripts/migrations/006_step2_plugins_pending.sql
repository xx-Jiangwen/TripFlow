-- Step 2: current draft trip for lock messages and per-user plugin state.
ALTER TABLE conversations
  ADD COLUMN current_trip_id CHAR(36) NULL AFTER user_id,
  ADD KEY idx_conversations_current_trip (current_trip_id);

CREATE TABLE IF NOT EXISTS plugin_credentials (
  user_id VARCHAR(128) NOT NULL,
  plugin_id VARCHAR(128) NOT NULL,
  encrypted_credentials MEDIUMBLOB NOT NULL,
  created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  PRIMARY KEY (user_id, plugin_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS plugin_user_state (
  user_id VARCHAR(128) NOT NULL,
  plugin_id VARCHAR(128) NOT NULL,
  enabled TINYINT(1) NOT NULL DEFAULT 1,
  created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3) ON UPDATE CURRENT_TIMESTAMP(3),
  PRIMARY KEY (user_id, plugin_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
