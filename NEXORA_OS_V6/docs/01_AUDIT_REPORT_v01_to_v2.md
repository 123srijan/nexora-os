# Phase 1 Audit Report: LeadPulse Lite v0.1 -> Pravya Systems Platform v2.0

| Area | v0.1 Finding | Risk Level | v2.0 Resolution |
| :--- | :--- | :---: | :--- |
| Password Hashing | Salted SHA-256 (fast hash, vulnerable to GPU brute-force) | High | Upgraded to memory-hard **scrypt (RFC 7914, N=16384)** with constant-time compare |
| Session Tokens | In-memory dict (lost on restart, no expiry, no logout) | High | Upgraded to signed **HS256 JWT** with `exp`, `jti`, and DB-backed `revoked_tokens` table |
| Multi-Tenancy | Single-tenant table (no `tenant_id` isolation) | Critical | Added `tenants` table + server-enforced `tenant_id` scoping on every SQL query |
| Admin Panel | None | Medium | Added dedicated `/api/admin/*` routes locked behind `require_super_admin` (403 for tenants) |
| Rate Limiting & XSS | Missing rate limiter & HTML escaping | High | Added sliding-window rate limiter, `html.escape` sanitization, and security headers |
| Scope Coverage | Basic lead table only | Medium | Integrated CRM, Communications, Tasks, AI Assistant, Workflows, Analytics, Team & Billing |
