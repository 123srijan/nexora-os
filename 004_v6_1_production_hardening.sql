-- Migration 004: NEXORA OS v6.1 Production Hardening
-- Repeatable & non-destructive. Preserves all existing v4/v5/v6 tables and rows.

CREATE TABLE IF NOT EXISTS workspace_subscriptions (
    org_id INTEGER PRIMARY KEY,
    plan_id TEXT NOT NULL DEFAULT 'starter',
    billing_cycle TEXT NOT NULL DEFAULT 'monthly',
    currency TEXT NOT NULL DEFAULT 'INR',
    status TEXT NOT NULL DEFAULT 'starter_limited',
    trial_start_at TEXT,
    trial_end_at TEXT,
    current_period_start TEXT,
    current_period_end TEXT,
    cancel_at_period_end INTEGER NOT NULL DEFAULT 0,
    provider TEXT DEFAULT '',
    provider_customer_id TEXT DEFAULT '',
    provider_subscription_id TEXT DEFAULT '',
    updated_at TEXT NOT NULL,
    FOREIGN KEY (org_id) REFERENCES organisations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS trial_eligibility_registry (
    fingerprint_hash TEXT PRIMARY KEY,
    first_org_id INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS billing_webhook_events (
    provider_event_id TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    event_type TEXT NOT NULL,
    org_id INTEGER,
    status TEXT NOT NULL DEFAULT 'processed',
    received_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS billing_invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL,
    provider TEXT NOT NULL,
    provider_ref TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    billing_cycle TEXT NOT NULL,
    amount REAL NOT NULL,
    currency TEXT NOT NULL DEFAULT 'INR',
    status TEXT NOT NULL DEFAULT 'paid',
    mode TEXT NOT NULL DEFAULT 'sandbox',
    receipt_url TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (org_id) REFERENCES organisations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS phone_otp_challenges (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    phone_hash TEXT NOT NULL,
    code_hash TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    used INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_states (
    state_token TEXT PRIMARY KEY,
    provider TEXT NOT NULL,
    user_id INTEGER,
    redirect_to TEXT DEFAULT '/app/dashboard',
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS user_auth_methods (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    method_type TEXT NOT NULL,
    identifier_masked TEXT NOT NULL,
    provider_subject_hash TEXT NOT NULL,
    verified INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE(method_type, provider_subject_hash),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_billing_inv_org ON billing_invoices(org_id, created_at);
CREATE INDEX IF NOT EXISTS idx_otp_phone ON phone_otp_challenges(phone_hash, created_at);
CREATE INDEX IF NOT EXISTS idx_auth_methods_user ON user_auth_methods(user_id);
