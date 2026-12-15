-- The newest turn allowed to mutate conversation-scoped state.  A turn whose
-- index differs from this value is stale and its writes must be refused.
ALTER TABLE conversations
  ADD COLUMN fence_turn INT NOT NULL DEFAULT 0;
