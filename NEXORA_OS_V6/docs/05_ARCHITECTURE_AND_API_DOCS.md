# Architecture & New v5.0 API Endpoints

All 52 v4.0 endpoints remain intact. New v5.0 endpoints:
- `GET /api/v5/status` — Version, DB engine, applied migrations, storage status, AI provider, payment safety lock.
- `GET /api/brand` & `PATCH /api/brand` — Read/update tenant brand config (`settings:write`).
- `GET /api/ai/agents` — List 6 specialized AI agents and current user's access.
- `POST /api/ai/agents/{agent_id}/chat` — Chat with `sales | marketing | finance | analyst | support | project` agent with RBAC and DB grounding.
- `GET /api/ai/history` — Retrieve persisted AI conversation history.
- `POST /api/auth/2fa/recovery-codes` & `POST /api/auth/2fa/verify-recovery` — Generate and verify one-time 2FA recovery codes.
- `POST /api/auth/verify-email/request` & `POST /api/auth/verify-email/confirm` — Email verification workflow.
- `GET /api/payments/config` & `POST /api/payments/create-checkout` — Razorpay/Stripe config & safety-locked checkout.
- `GET /api/support/analytics` — Ticket volume, priority breakdown, resolution rate.
- `GET /api/storage/status` — Storage backend & malware scanner telemetry.
- `GET /api/realtime/events` & `WS /ws/events?token=<JWT>` — Real-time event stream.
- `GET /manifest.json`, `GET /sw.js`, `GET /favicon.svg` — PWA assets.
