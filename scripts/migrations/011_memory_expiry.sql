-- Memory compression/forgetting slice 1: expiry timestamp on memory rows.
-- No created_at: age is measured from updated_at.

ALTER TABLE memory_items
  ADD COLUMN expires_at DATETIME(3) NULL AFTER updated_at,
  ADD KEY idx_memory_expiry (user_id, status, expires_at);
