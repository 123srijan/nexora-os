# NEXORA OS v5.0

Unified business operating system with a FastAPI backend, responsive web frontend, SQLite/PostgreSQL support, authentication, role-based access control, and automation workflows.
                         or
NEXORA OS is an ERP SaaS Platform — a business management system that combines CRM, finance, projects, AI agents, support, automation, and security in one platform.
## Deploy on Render

This repository includes `render.yaml`. In Render, choose **New + → Blueprint** (or create a Web Service from this repository) and review the configuration before deploying.

- Runtime: Python
- Link: https://nexora-os-qqx5.onrender.com
- Build: `pip install -r backend/requirements.txt`
- Start: `uvicorn main:app --app-dir backend --host 0.0.0.0 --port $PORT`
- Health check: `/api/health`

Set a persistent PostgreSQL `DATABASE_URL` before using the application for real business data. The default SQLite database on an ephemeral host filesystem is not durable. Configure persistent object storage or a persistent disk for uploaded documents before production use.

Never commit `.env` files, passwords, API keys, or production credentials.
