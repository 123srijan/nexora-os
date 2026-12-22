# NEXORA OS v6.1 — Production Hardening Handoff & Verification Checklist

## Summary of Changes
- **Auth & Sessions (`backend/main.py`, `backend/auth_providers.py`, `frontend/index.html`)**: Switched frontend to HttpOnly cookie sessions (`credentials: "same-origin"`); removed all `localStorage` auth token storage; added honest `/api/auth/providers`, Phone OTP (`E.164` normalization, SHA-256 hashed expiring codes, rate limiting, non-enumerating responses), Google & Facebook OAuth state endpoints, and connected-method management with self-lockout protection.
- **30-Day Workspace Trial & Billing (`backend/billing.py`, `backend/plans_config.json`, `migrations/004_v6_1_production_hardening.sql`)**: Per-workspace 30-day Growth trial (no card required, repeat-trial domain fingerprint safeguard, never deletes data on expiry), Razorpay/Stripe sandbox checkout, and HMAC-SHA256 verified idempotent webhooks (`billing_webhook_events`).
- **AI Agent Search & Filters (`backend/ai_agents.py`, `GET /api/ai/agents/search`)**: Search by name/description/capability + filters by category, status, and capability with zero-match explanation and Clear Filters.
- **9 Accessible Themes, Full EN/HI I18N, SEO & Routing (`frontend/index.html`, `/robots.txt`, `/sitemap.xml`)**: 9 WCAG 2.2 AA/AAA themes, full English & Hindi dictionary, browser `history.pushState` / `popstate` routing, semantic HTML, skip-link, and plain-language dashboard labels.

## Configuration Still Needed (Set in Render / OCI Secrets — Never Commit)
- `NEXORA_JWT_SECRET` (>= 32 random chars) & `DATABASE_URL` (`postgresql://...`)
- `SMS_PROVIDER`, `SMS_API_KEY` (for Phone OTP)
- `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`
- `FACEBOOK_APP_ID`, `FACEBOOK_APP_SECRET`, `FACEBOOK_REDIRECT_URI`
- `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET` + merchant KYC + owner approval to set `NEXORA_LIVE_PAYMENTS_ENABLED=true`
