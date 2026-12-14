-- Distinguish conversation drafts from trips the user explicitly saved.
ALTER TABLE trips
  ADD COLUMN origin VARCHAR(16) NOT NULL DEFAULT 'saved' AFTER status;

-- Existing rows already referenced by chat state are conversation drafts, even
-- though older code never recorded where they came from. Include current
-- conversation/topic references and historical message attribution.
UPDATE trips t
SET t.origin = 'topic'
WHERE EXISTS (
    SELECT 1 FROM conversations c WHERE c.current_trip_id = t.trip_id
  )
  OR EXISTS (
    SELECT 1 FROM conversation_topics ct WHERE ct.trip_id = t.trip_id
  )
  OR EXISTS (
    SELECT 1 FROM conversation_messages cm WHERE cm.trip_id = t.trip_id
  );
