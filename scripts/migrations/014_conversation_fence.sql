-- The newest turn allowed to mutate conversation-scoped state.  A turn whose
-- index differs from this value is stale and its writes must be refused.
SET @fence_turn_exists = (
  SELECT COUNT(*)
  FROM information_schema.COLUMNS
  WHERE TABLE_SCHEMA = DATABASE()
    AND TABLE_NAME = 'conversations'
    AND COLUMN_NAME = 'fence_turn'
);
SET @fence_turn_sql = IF(
  @fence_turn_exists = 0,
  'ALTER TABLE conversations ADD COLUMN fence_turn INT NOT NULL DEFAULT 0',
  'SELECT 1'
);
PREPARE fence_turn_stmt FROM @fence_turn_sql;
EXECUTE fence_turn_stmt;
DEALLOCATE PREPARE fence_turn_stmt;
