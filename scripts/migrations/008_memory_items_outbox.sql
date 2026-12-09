-- Step 3a: long-term memory, transactional search outbox, and legacy profile migration.
--
-- MySQL remains the source of truth. Outbox rows are written by application code
-- in the same transaction as each indexed business row; the Elasticsearch worker
-- can therefore rebuild its documents without ever becoming authoritative.

CREATE TABLE IF NOT EXISTS memory_items (
  id CHAR(36) NOT NULL,
  user_id VARCHAR(128) NOT NULL,
  scope VARCHAR(16) NOT NULL,
  trip_id CHAR(36) NULL,
  category VARCHAR(32) NOT NULL,
  value JSON NOT NULL,
  source VARCHAR(32) NOT NULL,
  status VARCHAR(16) NOT NULL,
  evidence JSON NOT NULL,
  updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3)
    ON UPDATE CURRENT_TIMESTAMP(3),
  version INT NOT NULL DEFAULT 1,
  PRIMARY KEY (id),
  KEY idx_memory_owner_status (user_id, status, scope, updated_at),
  KEY idx_memory_owner_trip (user_id, trip_id),
  CONSTRAINT fk_memory_user FOREIGN KEY (user_id) REFERENCES users (user_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS outbox (
  id BIGINT NOT NULL AUTO_INCREMENT,
  aggregate VARCHAR(32) NOT NULL,
  aggregate_id VARCHAR(128) NOT NULL,
  op VARCHAR(16) NOT NULL,
  payload JSON NOT NULL,
  created_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3),
  processed_at DATETIME(3) NULL,
  attempts INT NOT NULL DEFAULT 0,
  last_error TEXT NULL,
  PRIMARY KEY (id),
  KEY idx_outbox_pending (processed_at, attempts, id),
  KEY idx_outbox_aggregate (aggregate, aggregate_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- New installations may not have the legacy table. Existing installations do;
-- this makes the migration self-contained without changing the source of truth.
CREATE TABLE IF NOT EXISTS user_profiles (
  user_id VARCHAR(64) PRIMARY KEY,
  dietary_restrictions JSON NOT NULL,
  travel_style VARCHAR(32),
  budget_pref_cny INT,
  interests JSON,
  travel_companions JSON,
  version INT NOT NULL DEFAULT 0,
  created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
  updated_at DATETIME DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

INSERT INTO memory_items
  (id, user_id, scope, trip_id, category, value, source, status, evidence, version)
SELECT UUID(), p.user_id, 'global', NULL, 'diet', p.dietary_restrictions,
       'user_confirmed', 'active',
       JSON_OBJECT('migration', 'user_profiles', 'version', p.version), 1
FROM user_profiles p
WHERE JSON_LENGTH(p.dietary_restrictions) > 0
  AND NOT EXISTS (
    SELECT 1 FROM memory_items m
    WHERE m.user_id=p.user_id AND m.category='diet'
      AND JSON_UNQUOTE(JSON_EXTRACT(m.value, '$'))=JSON_UNQUOTE(JSON_EXTRACT(p.dietary_restrictions, '$'))
  );

INSERT INTO memory_items
  (id, user_id, scope, trip_id, category, value, source, status, evidence, version)
SELECT UUID(), p.user_id, 'trip', NULL, 'pace',
       JSON_OBJECT('style', p.travel_style),
       'user_confirmed', 'active',
       JSON_OBJECT('migration', 'user_profiles', 'version', p.version), 1
FROM user_profiles p
WHERE p.travel_style IS NOT NULL AND TRIM(p.travel_style) <> ''
  AND NOT EXISTS (
    SELECT 1 FROM memory_items m
    WHERE m.user_id=p.user_id AND m.category='pace'
      AND JSON_UNQUOTE(JSON_EXTRACT(m.value, '$.style'))=p.travel_style
  );

INSERT INTO memory_items
  (id, user_id, scope, trip_id, category, value, source, status, evidence, version)
SELECT UUID(), p.user_id, 'trip', NULL, 'interest', p.interests,
       'user_confirmed', 'active',
       JSON_OBJECT('migration', 'user_profiles', 'version', p.version), 1
FROM user_profiles p
WHERE p.interests IS NOT NULL AND JSON_LENGTH(p.interests) > 0
  AND NOT EXISTS (
    SELECT 1 FROM memory_items m
    WHERE m.user_id=p.user_id AND m.category='interest'
      AND JSON_UNQUOTE(JSON_EXTRACT(m.value, '$'))=JSON_UNQUOTE(JSON_EXTRACT(p.interests, '$'))
  );

INSERT INTO memory_items
  (id, user_id, scope, trip_id, category, value, source, status, evidence, version)
SELECT UUID(), p.user_id, 'trip', NULL, 'companion', p.travel_companions,
       'user_confirmed', 'active',
       JSON_OBJECT('migration', 'user_profiles', 'version', p.version), 1
FROM user_profiles p
WHERE p.travel_companions IS NOT NULL AND JSON_LENGTH(p.travel_companions) > 0
  AND NOT EXISTS (
    SELECT 1 FROM memory_items m
    WHERE m.user_id=p.user_id AND m.category='companion'
      AND JSON_UNQUOTE(JSON_EXTRACT(m.value, '$'))=JSON_UNQUOTE(JSON_EXTRACT(p.travel_companions, '$'))
  );

INSERT INTO outbox (aggregate, aggregate_id, op, payload)
SELECT 'memory_items', m.id, 'upsert', JSON_OBJECT('reason', 'profile_migration')
FROM memory_items m
WHERE JSON_UNQUOTE(JSON_EXTRACT(m.evidence, '$.migration'))='user_profiles'
  AND NOT EXISTS (
    SELECT 1 FROM outbox o
    WHERE o.aggregate='memory_items' AND o.aggregate_id=m.id
  );

ALTER TABLE user_profiles DROP COLUMN budget_pref_cny;
