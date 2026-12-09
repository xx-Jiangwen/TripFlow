ALTER TABLE trips ADD COLUMN travel_state JSON NULL, ADD COLUMN state_version INT NOT NULL DEFAULT 0;
CREATE TABLE IF NOT EXISTS conversations (
 id CHAR(36) NOT NULL, user_id VARCHAR(128) NOT NULL, created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
 PRIMARY KEY(id), KEY idx_conversations_user(user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
CREATE TABLE IF NOT EXISTS conversation_messages (
 id BIGINT NOT NULL AUTO_INCREMENT, conversation_id CHAR(36) NOT NULL, role VARCHAR(16) NOT NULL,
 content MEDIUMTEXT NULL, tool_calls JSON NULL, summary TEXT NULL, turn_index INT NOT NULL,
 topic_id CHAR(36) NULL, trip_id CHAR(36) NULL, created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
 PRIMARY KEY(id), KEY idx_messages_conversation(conversation_id,turn_index),
 CONSTRAINT fk_messages_conversation FOREIGN KEY(conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
CREATE TABLE IF NOT EXISTS artifacts (
 id VARCHAR(128) NOT NULL, conversation_id CHAR(36) NOT NULL, user_id VARCHAR(128) NOT NULL,
 renderer VARCHAR(32) NOT NULL, data JSON NOT NULL, provenance JSON NOT NULL,
 created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3), PRIMARY KEY(id), KEY idx_artifacts_owner(user_id,conversation_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
