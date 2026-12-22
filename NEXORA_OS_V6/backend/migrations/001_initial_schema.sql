-- Migration 001: Core NEXORA OS v4 -> v5 Base Schema (SQLite & PostgreSQL compatible)
-- Core tables are initialized by database.py base DDL and tracked here for versioned upgrades.
CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL
);
