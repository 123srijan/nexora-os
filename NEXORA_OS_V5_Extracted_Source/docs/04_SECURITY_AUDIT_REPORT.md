# Security Audit Report — NEXORA OS v5.0

- **Authentication**: `hashlib.scrypt` password hashing, HMAC-SHA256 JWTs with JTI revocation on logout, sliding-window rate limiting, and login audit trail.
- **2FA & Recovery**: RFC 6238 TOTP 2FA plus 8 one-time recovery codes (`POST /api/auth/2fa/recovery-codes`), stored only as SHA-256 hashes and invalidated immediately on use.
- **Email Verification**: One-time token flow (`POST /api/auth/verify-email/request` & `/confirm`).
- **Upload Security**: Strict allowlist (`.pdf, .png, .jpg, .jpeg, .webp, .csv, .xlsx, .xls, .docx, .doc, .txt, .md, .json`), 10 MB cap, blocked executable extensions (`.exe, .sh, .js, .html, .php, .svg`), and EICAR malware signature rejection verified in Test #14.
- **RBAC & Multi-Tenancy**: Granular role permissions (`owner, admin, manager, member`) enforced across all modules including the 6 AI agents and brand settings; cross-tenant isolation verified in Test #18.
- **PWA Cache Boundary**: `frontend/sw.js` explicitly bypasses caching for all `/api/*`, `/ws/*`, and non-GET requests.
