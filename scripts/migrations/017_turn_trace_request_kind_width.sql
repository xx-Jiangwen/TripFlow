-- Structured host actions include request kinds longer than the original
-- VARCHAR(16), notably attraction_confirm and hotel_select_nights. Widening
-- the existing column is idempotent and preserves every recorded trace.

ALTER TABLE agent_turn_traces
  MODIFY COLUMN request_kind VARCHAR(32) NOT NULL;
