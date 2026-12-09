-- Step 2b: topic membership, persisted TurnIntent, and draft trip status.
ALTER TABLE trips
  ADD COLUMN status VARCHAR(16) NOT NULL DEFAULT 'active' AFTER end_date;

ALTER TABLE conversations
  ADD COLUMN current_topic_id CHAR(36) NULL AFTER current_trip_id,
  ADD KEY idx_conversations_current_topic (current_topic_id);

ALTER TABLE conversation_messages
  ADD COLUMN intent JSON NULL AFTER topic_id;

CREATE TABLE IF NOT EXISTS conversation_topics (
  topic_id CHAR(36) NOT NULL,
  conversation_id CHAR(36) NOT NULL,
  user_id VARCHAR(128) NOT NULL,
  title VARCHAR(200) NOT NULL,
  trip_id CHAR(36) NULL,
  status VARCHAR(16) NOT NULL DEFAULT 'active',
  block JSON NULL,
  summary_version INT NOT NULL DEFAULT 0,
  last_turn_index INT NOT NULL DEFAULT 0,
  created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3)
    ON UPDATE CURRENT_TIMESTAMP(3),
  PRIMARY KEY (topic_id),
  KEY idx_topics_conversation_active (conversation_id, status, last_turn_index),
  KEY idx_topics_owner (user_id, conversation_id),
  CONSTRAINT fk_topics_conversation
    FOREIGN KEY (conversation_id) REFERENCES conversations(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
