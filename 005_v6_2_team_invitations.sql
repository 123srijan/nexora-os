-- Migration 005: Secure One-Time Team Invitations (Non-Destructive)
-- Replaces temporary password sharing with expiring, hashed one-time invitation tokens.

CREATE TABLE IF NOT EXISTS team_invitations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL,
    email TEXT NOT NULL,
    full_name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',
    department TEXT DEFAULT 'Operations',
    token_hash TEXT NOT NULL UNIQUE,
    invited_by TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    accepted_at TEXT,
    revoked_at TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (org_id) REFERENCES organisations(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_team_inv_org ON team_invitations(org_id, created_at);
CREATE INDEX IF NOT EXISTS idx_team_inv_email ON team_invitations(email);
