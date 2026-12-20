# Connector: full record access for agents

Intent: agents Chris sets up can read, add, change and delete CRM records over `/mcp`, only with a key Chris issued.

Approaches: (1) typed record tools over a registry of tables (chosen: row security keeps each call in one
workspace, secrets and account tables are simply not listed); (2) raw SQL (rejected: can reach password hashes
and other keys, and skips app rules); (3) one hand-written tool per action (rejected: large, always behind the schema).

Decisions:
- Keys get a scope. Existing keys stay `field` (the ten field tools). Only `scripts/mcp_token.py create --full` keys use record tools.
- Delete hides the row where the table allows it and needs `confirm=true` after a preview. Permanent erasure of an
  organization or person is a separate tool that needs the exact name.
- Not reachable: users, workspaces, keys, sessions, backups, sync bookkeeping, encrypted or hashed columns.
- Nothing sends mail: draft status, bookings and erasure flags are read only; opt-outs can be set, never cleared.
- Changes are journalled for `undo_last` (snapshots kept 30 days, scrubbed on erasure).
