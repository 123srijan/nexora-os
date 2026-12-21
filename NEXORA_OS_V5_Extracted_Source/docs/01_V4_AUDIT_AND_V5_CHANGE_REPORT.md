# NEXORA OS v5.0 — v4.0 Deep Audit & v5.0 Change Report

## 1. Critical Gaps Found in Pravya Systems OS v4.0
Before writing any v5.0 code, a full backup was saved (`pravya_os_v4_backup`) and every layer of v4.0 was audited:
1. **Unused PostgreSQL Container (Critical)**: `infra/docker-compose.yml` launched `postgres:16-alpine`, but `backend/database.py` ignored `DATABASE_URL` and always wrote to local SQLite.
2. **No Versioned Database Migrations**: Schema changes had no `schema_migrations` table or CLI migration runner.
3. **Single Generic AI Endpoint**: Lacked specialized department agents, per-agent RBAC checks, and persisted conversation history.
4. **Missing Security Hardening**: No 2FA one-time recovery codes, no email verification flow, and no file-extension allowlist or malware-scan hook on `/api/documents/upload`.
5. **No Payment Gateway Architecture**: No Razorpay/Stripe webhook verification or billing safety lock.
6. **No Real-Time Transport or PWA**: Missing WebSocket `/ws/events`, `manifest.json`, and `sw.js`.
7. **Hardcoded Branding & English-Only UI**: Brand name was hardcoded across templates and lacked Hindi (`hi`) support.

## 2. Verified Upgrades Implemented in v5.0
- **Configurable Brand System**: `backend/brand_config.json` + `GET/PATCH /api/brand` (per-tenant brand override with `settings:write` RBAC).
- **Dual-Driver Database + Migrations**: `backend/database.py` supports SQLite locally and pooled `psycopg2` PostgreSQL via `DATABASE_URL`, with `backend/migrations/001_initial_schema.sql`, `002_v5_enterprise_upgrades.sql`, `migrate.py`, and `alembic.ini`.
- **Docker Compose Fixed**: `infra/docker-compose.yml` now injects `DATABASE_URL=postgresql://...`, waits for `postgres` healthcheck, runs `migrate.py` before starting Uvicorn, and mounts persistent `nexora_uploads`.
- **6 Specialized AI Agents**: `backend/ai_agents.py` (`sales`, `marketing`, `finance`, `analyst`, `support`, `project`) with granular RBAC, persisted `ai_conversations`, tool calling, and strict separation of `real_data` vs `ai_suggestions`.
- **Security & Storage Upgrades**: 8 SHA-256 hashed 2FA recovery codes, email verification flow, file extension allowlist, EICAR malware scanner hook, and OCI Object Storage / S3 abstraction (`backend/storage.py`).
- **Payment Architecture**: `backend/payments.py` with Razorpay & Stripe HMAC-SHA256 webhook verifiers and `NEXORA_LIVE_PAYMENTS_ENABLED=false` hard safety lock.
- **Real-Time & PWA**: Authenticated `/ws/events` WebSocket hub, `/api/realtime/events` fallback, `manifest.json`, `favicon.svg`, and `sw.js` (strictly excluding `/api/*` from cache).
- **Bilingual UI (EN / हिंदी)**: Live English/Hindi switcher, guided onboarding, product tour, `Ctrl+K` command palette, and zero fake data by default.
