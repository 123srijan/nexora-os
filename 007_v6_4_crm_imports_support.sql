-- Migration 007: NEXORA OS v6.4 CRM Duplicate Safeguards, Bulk Import Center & Support Desk History
-- Additive and non-destructive. Preserves all existing production data and handles existing duplicates safely.

CREATE TABLE IF NOT EXISTS import_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL,
    created_by TEXT NOT NULL,
    source_type TEXT NOT NULL,
    source_filename TEXT DEFAULT '',
    target_type TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'preview',
    total_rows INTEGER NOT NULL DEFAULT 0,
    imported_count INTEGER NOT NULL DEFAULT 0,
    skipped_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    rows_json TEXT NOT NULL DEFAULT '[]',
    summary_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    committed_at TEXT,
    FOREIGN KEY (org_id) REFERENCES organisations(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS ticket_replies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL,
    ticket_id INTEGER NOT NULL,
    author_email TEXT NOT NULL,
    reply_type TEXT NOT NULL DEFAULT 'reply',
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (org_id) REFERENCES organisations(id) ON DELETE CASCADE,
    FOREIGN KEY (ticket_id) REFERENCES support_tickets(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS customer_merge_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL,
    kept_customer_id INTEGER NOT NULL,
    merged_customer_id INTEGER NOT NULL,
    merged_by TEXT NOT NULL,
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY (org_id) REFERENCES organisations(id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_import_batches_org ON import_batches(org_id, created_at);
CREATE INDEX IF NOT EXISTS idx_ticket_replies_ticket ON ticket_replies(org_id, ticket_id, created_at);
CREATE INDEX IF NOT EXISTS idx_cust_merge_org ON customer_merge_history(org_id, created_at);
