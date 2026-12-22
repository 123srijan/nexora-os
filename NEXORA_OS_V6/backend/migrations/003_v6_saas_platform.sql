-- Migration 003: NEXORA OS v6.0 SaaS Platform Expansion
-- Adds: multi-org memberships, 9-step onboarding state, knowledge base,
-- content calendar, SEO tasks, internal messages, notification preferences,
-- templates, public contact submissions, and custom dashboard layouts.

CREATE TABLE IF NOT EXISTS org_memberships (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    org_id INTEGER NOT NULL,
    role TEXT NOT NULL DEFAULT 'owner',
    created_at TEXT NOT NULL,
    UNIQUE(user_id, org_id),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (org_id) REFERENCES organisations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS onboarding_state (
    org_id INTEGER PRIMARY KEY,
    current_step INTEGER NOT NULL DEFAULT 1,
    completed INTEGER NOT NULL DEFAULT 0,
    industry TEXT DEFAULT '',
    selected_modules_json TEXT DEFAULT '["crm","leads","projects","finance","ai","support"]',
    updated_at TEXT NOT NULL,
    FOREIGN KEY (org_id) REFERENCES organisations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS knowledge_base_articles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    category TEXT DEFAULT 'General',
    content TEXT NOT NULL,
    author_email TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (org_id) REFERENCES organisations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS content_calendar (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    channel TEXT DEFAULT 'LinkedIn',
    publish_date TEXT DEFAULT '',
    status TEXT DEFAULT 'planned',
    notes TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    FOREIGN KEY (org_id) REFERENCES organisations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS seo_tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL,
    keyword TEXT NOT NULL,
    target_page TEXT DEFAULT '/',
    priority TEXT DEFAULT 'MEDIUM',
    status TEXT DEFAULT 'todo',
    created_at TEXT NOT NULL,
    FOREIGN KEY (org_id) REFERENCES organisations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS internal_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL,
    sender_email TEXT NOT NULL,
    channel TEXT DEFAULT 'general',
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (org_id) REFERENCES organisations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS notification_preferences (
    user_id INTEGER PRIMARY KEY,
    email_alerts INTEGER NOT NULL DEFAULT 0,
    lead_alerts INTEGER NOT NULL DEFAULT 1,
    support_alerts INTEGER NOT NULL DEFAULT 1,
    invoice_reminders INTEGER NOT NULL DEFAULT 1,
    workflow_alerts INTEGER NOT NULL DEFAULT 1,
    security_alerts INTEGER NOT NULL DEFAULT 1,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS resource_templates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    category TEXT DEFAULT 'Proposal',
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (org_id) REFERENCES organisations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS public_contact_submissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name TEXT NOT NULL,
    email TEXT NOT NULL,
    company TEXT DEFAULT '',
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS dashboard_layouts (
    user_id INTEGER PRIMARY KEY,
    widgets_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_kb_org ON knowledge_base_articles(org_id);
CREATE INDEX IF NOT EXISTS idx_content_cal_org ON content_calendar(org_id, publish_date);
CREATE INDEX IF NOT EXISTS idx_seo_org ON seo_tasks(org_id, status);
CREATE INDEX IF NOT EXISTS idx_msg_org ON internal_messages(org_id, created_at);
CREATE INDEX IF NOT EXISTS idx_memberships_user ON org_memberships(user_id);
