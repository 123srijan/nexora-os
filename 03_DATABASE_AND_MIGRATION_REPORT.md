# Database & Migration Architecture Report

- **Local Development**: SQLite (`WAL` mode, `PRAGMA foreign_keys = ON`, `busy_timeout = 5000`).
- **Production (Docker / Oracle Cloud)**: PostgreSQL 16 (`psycopg2.pool.ThreadedConnectionPool`, configurable `DB_POOL_MIN` / `DB_POOL_MAX`) activated automatically whenever `DATABASE_URL=postgresql://...` is set.
- **SQL Dialect Translation**: `database._translate_sql_for_pg()` translates `?` placeholders to `%s`, `INTEGER PRIMARY KEY AUTOINCREMENT` to `SERIAL PRIMARY KEY`, and appends `RETURNING id` on inserts.
- **Versioned Migrations**: Tracked in `schema_migrations` table via `backend/migrations/001_initial_schema.sql` and `002_v5_enterprise_upgrades.sql`. Run idempotently on startup and via `python3 backend/migrations/migrate.py`.
- **Persistence Verified**: Automated test #19 (`t19_restart_persistence_verification`) reloads the database and FastAPI modules from disk and confirms customers, brand overrides, and 12 AI conversation messages survive restarts intact.
