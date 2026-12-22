-- Migration 006: NEXORA OS v6.3 OAuth PKCE, Session Versioning, Email Delivery & AI Usage Guardrails
-- Non-destructive & repeatable. Preserves all existing customer data and tables.

CREATE TABLE IF NOT EXISTS ai_usage_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    agent_id TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'ok',
    fallback_used INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (org_id) REFERENCES organisations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS email_delivery_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER,
    email_type TEXT NOT NULL,
    recipient_hash TEXT NOT NULL,
    provider TEXT NOT NULL,
    provider_message_id TEXT DEFAULT '',
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ai_usage_org_date ON ai_usage_logs(org_id, created_at);
CREATE INDEX IF NOT EXISTS idx_email_logs_org ON email_delivery_logs(org_id, created_at);
