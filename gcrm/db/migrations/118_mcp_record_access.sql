-- Migration 118: connector keys get a scope ('field' = the field tools, 'full' = also the record
-- tools), and record changes can be journalled for undo_last. Safe to run twice.
ALTER TABLE mcp_tokens ADD COLUMN IF NOT EXISTS scope TEXT NOT NULL DEFAULT 'field';
ALTER TABLE mcp_tokens DROP CONSTRAINT IF EXISTS mcp_tokens_scope_check;
ALTER TABLE mcp_tokens ADD CONSTRAINT mcp_tokens_scope_check CHECK (scope IN ('field', 'full'));
ALTER TABLE mcp_actions DROP CONSTRAINT IF EXISTS mcp_actions_kind_check;
ALTER TABLE mcp_actions ADD CONSTRAINT mcp_actions_kind_check CHECK (kind IN (
    'organization_added', 'person_added', 'organization_activity', 'person_activity',
    'organization_ratings', 'person_ratings', 'next_step', 'organization_edited', 'record'));
