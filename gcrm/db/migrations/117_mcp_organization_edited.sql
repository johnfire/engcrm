-- Migration 117: the connector can now correct an organization (update_organization), and undo_last
-- takes that back, so mcp_actions accepts the new kind. Safe to run twice.
ALTER TABLE mcp_actions DROP CONSTRAINT IF EXISTS mcp_actions_kind_check;
ALTER TABLE mcp_actions ADD CONSTRAINT mcp_actions_kind_check CHECK (kind IN (
    'organization_added', 'person_added', 'organization_activity', 'person_activity',
    'organization_ratings', 'person_ratings', 'next_step', 'organization_edited'));
