-- Persisted multi-city route constraints and in-progress missing-leg choices.
-- Route drafts are conversation-scoped and always accessed with the owner id.
ALTER TABLE conversations ADD COLUMN route_draft JSON NULL;
