# User & Developer Manual — NEXORA OS v5.0

## Local Quickstart (SQLite)
```bash
cd nexora_os_v5/backend
pip install -r requirements.txt
python3 migrations/migrate.py
uvicorn main:app --reload --port 8000
```
Open `http://localhost:8000` in your browser.

## Switching to PostgreSQL
Set `DATABASE_URL=postgresql://nexora:<password>@localhost:5432/nexora_os` before running `migrate.py` and `uvicorn`.

## Rebranding in 1 Minute
Edit `backend/brand_config.json` (global default) or use **Brand & Settings** inside the UI (`PATCH /api/brand`).
