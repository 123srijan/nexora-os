# NEXORA OS v6.0 — API Reference, Render & Oracle Cloud Deployment

## New v6.0 Backend Endpoints
- `GET /app` & `GET /app/{path}` — Backend-enforced authentication gate (returns `401` if unauthenticated or revoked).
- `GET /api/v6/status` — Version 6.0.0 health, DB engine, applied migrations (3), Google OAuth & payment lock status.
- `POST /api/v6/auth/register` — Full registration with password confirmation, industry, terms acceptance, and HttpOnly session cookie.
- `POST /api/v6/auth/login` & `POST /api/v6/auth/login/2fa` — Enforced 2FA challenge flow supporting TOTP + one-time recovery codes.
- `GET /api/orgs/mine`, `POST /api/orgs/create`, `POST /api/orgs/switch/{org_id}` — Multi-organisation switching with strict tenant isolation.
- `GET/PATCH /api/onboarding`, `GET/PATCH /api/dashboard/layout` — Onboarding & custom widget persistence.
- `GET/POST /api/knowledge-base`, `/api/marketing/content-calendar`, `/api/marketing/seo`, `/api/messages`, `/api/templates`, `GET/PATCH /api/notifications/preferences`, `POST /api/public/contact`, `GET /api/search?q=...`.

## Production Database Enforcement
When `NEXORA_ENV=production` is set (as configured in `render.yaml` and `infra/docker-compose.yml`), `backend/database.py` **refuses to silently fall back to SQLite** and requires a valid `postgresql://` `DATABASE_URL`.

## Deploying to Render (`https://nexora-os-qqx5.onrender.com/`)
1. Push `nexora_os_v6` to your GitHub repo connected to Render.
2. Render reads `render.yaml`, provisions the managed PostgreSQL database (`nexora-postgres`), runs `python3 backend/migrations/migrate.py`, and starts `uvicorn`.
3. Verify `GET /api/v6/status` shows `"db_engine": "postgresql"` and 3 applied migrations.

## Known Limitations
- `https://nexora-os-qqx5.onrender.com/` returned an automated fetch opt-out (`URL_FETCH_STATUS_GOOGLE_EXTENDED_OPT_OUT`) during static web inspection, so the upgrade was audited directly against the exact v5.0 source repository on disk.
- Live PostgreSQL, Google OAuth, external LLM API keys, SMTP email delivery, and Razorpay/Stripe live payments require your environment credentials in `.env` / Render Dashboard before activation.
