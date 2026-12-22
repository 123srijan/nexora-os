#!/usr/bin/env python3
"""CLI Migration Runner for NEXORA OS v5.0 (SQLite & PostgreSQL)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import database  # noqa: E402


def main() -> int:
    database.init_db()
    applied = database.get_applied_migrations()
    print(f"NEXORA OS Migration Runner — Engine: {database.get_db_engine()}")
    print(f"Applied migrations ({len(applied)}): {', '.join(applied)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
