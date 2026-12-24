"""NEXORA OS v5.0 Database Layer — Dual SQLite (local) & PostgreSQL (production) with pooling & migrations."""
from __future__ import annotations

import contextlib
import datetime
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Iterator

BASE_DIR = Path(__file__).resolve().parent
MIGRATIONS_DIR = BASE_DIR / "migrations"

try:
    import psycopg2  # type: ignore
    import psycopg2.extras  # type: ignore
    import psycopg2.pool  # type: ignore
    HAS_PSYCOPG2 = True
except ImportError:
    psycopg2 = None
    HAS_PSYCOPG2 = False

_PG_POOL = None


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def get_database_url() -> str:
    url = os.environ.get("DATABASE_URL", "").strip()
    env_mode = os.environ.get("NEXORA_ENV", "development").strip().lower()
    if env_mode == "production":
        if not url or not (url.lower().startswith("postgresql://") or url.lower().startswith("postgres://")):
            raise RuntimeError(
                "NEXORA_ENV=production requires a valid PostgreSQL DATABASE_URL. "
                "Silent fallback to SQLite is disabled in production."
            )
    if url:
        return url
    db_path = os.environ.get("NEXORA_DB_PATH") or os.environ.get("PRAVYA_DB_PATH") or str(BASE_DIR / "nexora_os.db")
    return f"sqlite:///{db_path}"


def get_db_engine() -> str:
    url = get_database_url().lower()
    if url.startswith("postgresql://") or url.startswith("postgres://"):
        return "postgresql"
    return "sqlite"


def _sqlite_path() -> str:
    url = get_database_url()
    if url.startswith("sqlite:///"):
        return url[len("sqlite:///"):]
    return os.environ.get("NEXORA_DB_PATH") or os.environ.get("PRAVYA_DB_PATH") or str(BASE_DIR / "nexora_os.db")


_TABLES_WITHOUT_ID = {
    "onboarding_state",
    "revoked_tokens",
    "password_reset_tokens",
    "notification_preferences",
    "dashboard_layouts",
    "workspace_subscriptions",
    "trial_eligibility_registry",
    "billing_webhook_events",
    "oauth_states",
    "schema_migrations",
    "org_brand_settings",
}


def _extract_insert_table(sql: str) -> str | None:
    m = re.match(r"^\s*INSERT\s+(?:OR\s+(?:IGNORE|REPLACE)\s+)?INTO\s+([a-zA-Z0-9_]+)", sql, flags=re.IGNORECASE)
    return m.group(1).lower() if m else None


def _translate_sql_for_pg(sql: str) -> str:
    """Translate SQLite-style placeholders, AUTOINCREMENT, and INSERT OR IGNORE to PostgreSQL."""
    out = sql.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY")
    if re.match(r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\s+", out, flags=re.IGNORECASE):
        out = re.sub(r"^(\s*)INSERT\s+OR\s+IGNORE\s+INTO\s+", r"\1INSERT INTO ", out, count=1, flags=re.IGNORECASE)
        if "ON CONFLICT" not in out.upper():
            out = out.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
    out = re.sub(r"\?", "%s", out)
    return out


class PgRow(dict):
    """sqlite3.Row-compatible dict wrapper supporting both row['col'] and row[0] integer indexing."""

    def __init__(self, mapping):
        super().__init__(mapping)
        self._values = tuple(mapping.values())

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


class PgCursorWrapper:
    def __init__(self, cur):
        self._cur = cur
        self.lastrowid = None

    def fetchone(self):
        row = self._cur.fetchone()
        return PgRow(row) if row is not None else None

    def fetchall(self):
        return [PgRow(r) for r in self._cur.fetchall()]

    @property
    def rowcount(self):
        return self._cur.rowcount


class PgConnWrapper:
    """Provides a sqlite3-compatible interface over a pooled psycopg2 connection."""

    def __init__(self, pool):
        self._pool = pool
        self._conn = pool.getconn()

    def execute(self, sql: str, params: tuple | list = ()):
        cur = self._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
        table_name = _extract_insert_table(sql)
        pg_sql = _translate_sql_for_pg(sql)
        wants_returning_id = (
            table_name is not None
            and table_name not in _TABLES_WITHOUT_ID
            and "RETURNING" not in pg_sql.upper()
        )
        if wants_returning_id:
            pg_sql = pg_sql.rstrip().rstrip(";") + " RETURNING id"
        cur.execute(pg_sql, params or ())
        wrapper = PgCursorWrapper(cur)
        if wants_returning_id:
            try:
                row = cur.fetchone()
                if row and "id" in row:
                    wrapper.lastrowid = row["id"]
            except Exception:
                pass
        return wrapper

    def executescript(self, script: str):
        cur = self._conn.cursor()
        for stmt in script.split(";"):
            stmt = stmt.strip()
            if stmt:
                cur.execute(_translate_sql_for_pg(stmt))

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        try:
            # Ensure failed/uncommitted transactions never poison pooled connections
            if getattr(self._conn, "closed", 0) == 0:
                self._conn.rollback()
        except Exception:
            pass
        self._pool.putconn(self._conn)


def _get_pg_pool():
    global _PG_POOL
    if _PG_POOL is None:
        if not HAS_PSYCOPG2:
            raise RuntimeError("DATABASE_URL points to PostgreSQL, but psycopg2-binary is not installed.")
        min_c = int(os.environ.get("DB_POOL_MIN", "2"))
        max_c = int(os.environ.get("DB_POOL_MAX", "15"))
        _PG_POOL = psycopg2.pool.ThreadedConnectionPool(min_c, max_c, dsn=get_database_url())
    return _PG_POOL


def get_conn():
    if get_db_engine() == "postgresql":
        return PgConnWrapper(_get_pg_pool())
    db_file = _sqlite_path()
    Path(db_file).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_file, check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    return conn


@contextlib.contextmanager
def transaction() -> Iterator[Any]:
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


CORE_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS organisations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    slug TEXT NOT NULL UNIQUE,
    currency TEXT NOT NULL DEFAULT 'INR',
    timezone TEXT NOT NULL DEFAULT 'Asia/Kolkata',
    theme TEXT NOT NULL DEFAULT 'dark',
    plan TEXT NOT NULL DEFAULT 'starter',
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS roles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS permissions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    role_name TEXT NOT NULL,
    permission_key TEXT NOT NULL,
    UNIQUE(role_name, permission_key)
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    full_name TEXT NOT NULL,
    email TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member',
    department TEXT NOT NULL DEFAULT 'General',
    is_active INTEGER NOT NULL DEFAULT 1,
    totp_secret TEXT NOT NULL DEFAULT '',
    totp_enabled INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS revoked_tokens (
    jti TEXT PRIMARY KEY,
    exp INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    company TEXT NOT NULL DEFAULT '',
    email TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'SMB',
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS communications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    customer_id INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    channel TEXT NOT NULL DEFAULT 'Email',
    summary TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS leads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    company TEXT NOT NULL DEFAULT '',
    contact TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'Website',
    message TEXT NOT NULL DEFAULT '',
    score INTEGER NOT NULL DEFAULT 50,
    tier TEXT NOT NULL DEFAULT 'WARM',
    status TEXT NOT NULL DEFAULT 'NEW',
    assigned_to TEXT NOT NULL DEFAULT '',
    est_value REAL NOT NULL DEFAULT 0,
    followup_at TEXT NOT NULL DEFAULT '',
    ai_draft TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    customer_id INTEGER REFERENCES customers(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    priority TEXT NOT NULL DEFAULT 'MEDIUM',
    progress INTEGER NOT NULL DEFAULT 0,
    deadline TEXT NOT NULL DEFAULT '',
    owner_email TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'TODO',
    priority TEXT NOT NULL DEFAULT 'MEDIUM',
    assignee_email TEXT NOT NULL DEFAULT '',
    due_date TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workflows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    trigger_type TEXT NOT NULL DEFAULT 'webhook',
    n8n_webhook_url TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 0,
    runs_count INTEGER NOT NULL DEFAULT 0,
    last_status TEXT NOT NULL DEFAULT 'IDLE',
    nodes_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS workflow_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    workflow_id INTEGER NOT NULL REFERENCES workflows(id) ON DELETE CASCADE,
    status TEXT NOT NULL,
    detail TEXT NOT NULL,
    executed_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS financial_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    record_type TEXT NOT NULL,
    category TEXT NOT NULL,
    amount REAL NOT NULL,
    tax_amount REAL NOT NULL DEFAULT 0,
    description TEXT NOT NULL DEFAULT '',
    record_date TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    invoice_number TEXT NOT NULL,
    customer_id INTEGER REFERENCES customers(id) ON DELETE SET NULL,
    customer_name TEXT NOT NULL DEFAULT '',
    amount REAL NOT NULL,
    tax_amount REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'PENDING',
    due_date TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS campaigns (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    channel TEXT NOT NULL DEFAULT 'LinkedIn',
    campaign_type TEXT NOT NULL DEFAULT 'Content',
    status TEXT NOT NULL DEFAULT 'DRAFT',
    budget REAL NOT NULL DEFAULT 0,
    leads_generated INTEGER NOT NULL DEFAULT 0,
    scheduled_date TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS products (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    plan_tier TEXT NOT NULL DEFAULT 'Starter',
    monthly_price REAL NOT NULL DEFAULT 0,
    currency TEXT NOT NULL DEFAULT 'INR',
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS subscriptions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    customer_id INTEGER REFERENCES customers(id) ON DELETE SET NULL,
    product_id INTEGER REFERENCES products(id) ON DELETE SET NULL,
    customer_name TEXT NOT NULL DEFAULT '',
    product_name TEXT NOT NULL DEFAULT '',
    mrr REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'ACTIVE',
    renewal_date TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    folder TEXT NOT NULL DEFAULT 'General',
    filename TEXT NOT NULL,
    stored_path TEXT NOT NULL,
    mime_type TEXT NOT NULL DEFAULT 'application/octet-stream',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    customer_id INTEGER REFERENCES customers(id) ON DELETE SET NULL,
    project_id INTEGER REFERENCES projects(id) ON DELETE SET NULL,
    uploaded_by TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    category TEXT NOT NULL DEFAULT 'SYSTEM',
    message TEXT NOT NULL,
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    actor_email TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_leads_org ON leads(org_id);
CREATE INDEX IF NOT EXISTS idx_customers_org ON customers(org_id);
CREATE INDEX IF NOT EXISTS idx_projects_org ON projects(org_id);
CREATE INDEX IF NOT EXISTS idx_tasks_org ON tasks(org_id);
CREATE INDEX IF NOT EXISTS idx_finance_org ON financial_records(org_id);
CREATE INDEX IF NOT EXISTS idx_invoices_org ON invoices(org_id);
CREATE INDEX IF NOT EXISTS idx_notifications_org ON notifications(org_id);
CREATE INDEX IF NOT EXISTS idx_audit_org ON audit_logs(org_id);

CREATE TABLE IF NOT EXISTS support_tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    ticket_number TEXT NOT NULL,
    customer_name TEXT NOT NULL,
    category TEXT NOT NULL DEFAULT 'General',
    priority TEXT NOT NULL DEFAULT 'MEDIUM',
    status TEXT NOT NULL DEFAULT 'OPEN',
    subject TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    assignee_email TEXT NOT NULL DEFAULT '',
    ai_suggestion TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS login_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id INTEGER NOT NULL REFERENCES organisations(id) ON DELETE CASCADE,
    user_email TEXT NOT NULL,
    ip_address TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'SUCCESS',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS password_reset_tokens (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    exp INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_tickets_org ON support_tickets(org_id);
CREATE INDEX IF NOT EXISTS idx_login_hist_org ON login_history(org_id);

"""


def _ensure_v5_columns(conn) -> None:
    """Safely add new v5/v6 columns to existing SQLite or PostgreSQL databases without losing data."""
    if get_db_engine() == "postgresql":
        conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS email_verified INTEGER NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS session_version INTEGER NOT NULL DEFAULT 1")
        conn.execute("ALTER TABLE organisations ADD COLUMN IF NOT EXISTS industry TEXT DEFAULT ''")
        return
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
    if "email_verified" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN email_verified INTEGER NOT NULL DEFAULT 0")
    if "session_version" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN session_version INTEGER NOT NULL DEFAULT 1")
    org_cols = {r["name"] for r in conn.execute("PRAGMA table_info(organisations)").fetchall()}
    if "industry" not in org_cols:
        conn.execute("ALTER TABLE organisations ADD COLUMN industry TEXT DEFAULT ''")


def _ensure_v6_3_columns(conn) -> None:
    """Safely add PKCE/nonce columns to oauth_states after migrations run (non-destructive)."""
    if get_db_engine() == "postgresql":
        conn.execute("ALTER TABLE oauth_states ADD COLUMN IF NOT EXISTS code_verifier TEXT DEFAULT ''")
        conn.execute("ALTER TABLE oauth_states ADD COLUMN IF NOT EXISTS nonce TEXT DEFAULT ''")
        conn.execute("ALTER TABLE oauth_states ADD COLUMN IF NOT EXISTS redirect_uri TEXT DEFAULT ''")
        return
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(oauth_states)").fetchall()}
    if cols:
        if "code_verifier" not in cols:
            conn.execute("ALTER TABLE oauth_states ADD COLUMN code_verifier TEXT DEFAULT ''")
        if "nonce" not in cols:
            conn.execute("ALTER TABLE oauth_states ADD COLUMN nonce TEXT DEFAULT ''")
        if "redirect_uri" not in cols:
            conn.execute("ALTER TABLE oauth_states ADD COLUMN redirect_uri TEXT DEFAULT ''")


def _ensure_v6_4_columns(conn) -> None:
    """Safely add email_normalized columns to customers and leads without breaking existing duplicates."""
    if get_db_engine() == "postgresql":
        conn.execute("ALTER TABLE customers ADD COLUMN IF NOT EXISTS email_normalized TEXT NOT NULL DEFAULT ''")
        conn.execute("ALTER TABLE leads ADD COLUMN IF NOT EXISTS email_normalized TEXT NOT NULL DEFAULT ''")
    else:
        c_cols = {r["name"] for r in conn.execute("PRAGMA table_info(customers)").fetchall()}
        if "email_normalized" not in c_cols:
            conn.execute("ALTER TABLE customers ADD COLUMN email_normalized TEXT NOT NULL DEFAULT ''")
        l_cols = {r["name"] for r in conn.execute("PRAGMA table_info(leads)").fetchall()}
        if "email_normalized" not in l_cols:
            conn.execute("ALTER TABLE leads ADD COLUMN email_normalized TEXT NOT NULL DEFAULT ''")
    conn.execute("UPDATE customers SET email_normalized = LOWER(TRIM(email)) WHERE email != '' AND (email_normalized IS NULL OR email_normalized = '')")
    conn.execute("UPDATE leads SET email_normalized = LOWER(TRIM(contact)) WHERE contact LIKE ? AND (email_normalized IS NULL OR email_normalized = '')", ("%@%",))
    conn.execute("CREATE INDEX IF NOT EXISTS idx_customers_org_email_norm ON customers(org_id, email_normalized)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_leads_org_email_norm ON leads(org_id, email_normalized)")


def run_migrations(conn) -> list[str]:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations (version TEXT PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
    )
    existing = {r["version"] for r in conn.execute("SELECT version FROM schema_migrations").fetchall()}
    applied_now: list[str] = []
    for sql_file in sorted(MIGRATIONS_DIR.glob("*.sql")):
        ver = sql_file.stem.split("_")[0]
        if ver in existing:
            continue
        script = sql_file.read_text(encoding="utf-8")
        conn.executescript(script)
        conn.execute(
            "INSERT INTO schema_migrations (version, name, applied_at) VALUES (?, ?, ?)",
            (ver, sql_file.name, utc_now()),
        )
        applied_now.append(sql_file.name)
    return applied_now


def get_applied_migrations() -> list[str]:
    conn = get_conn()
    try:
        rows = conn.execute("SELECT name FROM schema_migrations ORDER BY version").fetchall()
        return [r["name"] for r in rows]
    except Exception:
        return []
    finally:
        conn.close()


def init_db() -> None:
    conn = get_conn()
    try:
        conn.executescript(CORE_SCHEMA_SQL)
        _ensure_v5_columns(conn)
        run_migrations(conn)
        _ensure_v6_3_columns(conn)
        _ensure_v6_4_columns(conn)
        conn.commit()
    finally:
        conn.close()
