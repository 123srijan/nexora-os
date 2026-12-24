# NEXORA OS v6.3 — Production Setup, Integrations & Security Guide

This guide explains how to configure your existing Render service (`nexora-os`, root directory `NEXORA_OS_V6`) in plain language, without creating duplicate services or losing PostgreSQL data.

---

## 1. Data Durability & Storage Honesty

- **Business Records (Accounts, Workspaces, CRM, Projects, Tasks, Finance, Tickets, Invites)**: Stored in your existing **PostgreSQL** database via `DATABASE_URL`. Signing out, closing your browser, or deploying a new version does **not** delete these records. In `NEXORA_ENV=production`, NEXORA OS refuses to silently fall back to SQLite.
- **Uploaded Binary Files (`/api/documents/upload`)**: Render's default container filesystem is **ephemeral** (files stored on local disk are wiped on container restart/redeploy). See Render's official Persistent Disks documentation: https://render.com/docs/disks.
  - NEXORA OS now honestly reports `durable_across_deploys: false` on local ephemeral disk.
  - To make uploaded files survive deployments, either:
    1. Attach a **Render Persistent Disk** (paid Render feature) mounted at `/var/data/uploads` and set `NEXORA_STORAGE_BACKEND=persistent_disk`, `NEXORA_PERSISTENT_DISK=true`, `NEXORA_UPLOAD_DIR=/var/data/uploads`, **or**
    2. Use S3-compatible object storage (Cloudflare R2, AWS S3, or OCI Object Storage) and configure `NEXORA_STORAGE_BACKEND=s3`, `NEXORA_OBJECT_BUCKET`, `NEXORA_OBJECT_ENDPOINT`.

---

## 2. Exact OAuth Callback URLs Produced by Code

Register these exact URLs in your provider dashboards (replacing the domain only if you attach a custom domain and update `NEXORA_PUBLIC_URL`):

- **Google OAuth / OpenID Connect**:
  `https://nexora-os-qqx5.onrender.com/api/auth/oauth/google/callback`
- **Meta / Facebook Login (Graph API v27.0)**:
  `https://nexora-os-qqx5.onrender.com/api/auth/oauth/facebook/callback`

---

## 3. Provider Setup & Official Documentation

### A. Transactional Email — Resend (Password Reset & Team Invitations)
- **Official Docs & Pricing**: https://resend.com/pricing
- **Dashboard Steps**:
  1. Create a Resend account and add your domain under **Domains**.
  2. Add the DNS records (SPF, DKIM, DMARC) Resend gives you in your domain registrar and wait for **Verified** status.
  3. Create an API key with sending access and paste it into Render -> Environment -> `RESEND_API_KEY`.
  4. Set `NEXORA_EMAIL_FROM` to a verified sender address (e.g., `NEXORA OS <no-reply@yourdomain.com>`).
- **Costs & Limits**: Resend offers a Free tier (up to 3 custom domains, daily/monthly send limits) and Pro ($20/month for 50,000 emails/month as of December 2026). Free tiers can change at any time.

### B. Google Sign-In (OIDC + PKCE)
- **Official Docs**:
  - https://developers.google.com/identity/openid-connect/openid-connect
  - https://developers.google.com/identity/openid-connect/reference
  - https://developers.google.com/identity/account-linking/oauth-linking
- **Dashboard Steps**:
  1. Open Google Cloud Console -> **APIs & Services -> OAuth consent screen** and configure app name, support email, and Privacy/Terms URLs.
  2. Go to **Credentials -> Create Credentials -> OAuth client ID -> Web application**.
  3. Under **Authorized redirect URIs**, add:
     `https://nexora-os-qqx5.onrender.com/api/auth/oauth/google/callback`
  4. Copy the Client ID and Client Secret into Render -> Environment -> `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`, and set `GOOGLE_REDIRECT_URI` to the exact callback URL above.
- **Security**: NEXORA uses Authorization Code + PKCE (S256), single-use `state`, `nonce`, and verifies `aud`, `iss`, `exp`, `nonce`, and `email_verified` server-side before signing in or linking accounts.

### C. Facebook Sign-In (Meta Graph API v27.0)
- **Official Docs**:
  - https://developers.facebook.com/documentation/facebook-login/guides/advanced/manual-flow
  - https://developers.facebook.com/documentation/facebook-login/guides/access-tokens
- **Dashboard Steps**:
  1. Open Meta for Developers -> create/select your app -> add **Facebook Login**.
  2. Under **Valid OAuth Redirect URIs**, add:
     `https://nexora-os-qqx5.onrender.com/api/auth/oauth/facebook/callback`
  3. Copy App ID and App Secret into Render -> Environment -> `FACEBOOK_APP_ID` and `FACEBOOK_APP_SECRET`, and set `FACEBOOK_REDIRECT_URI` to the exact callback URL above.
- **Security**: NEXORA validates `state`, exchanges `code` server-side, inspects the token with `debug_token` (verifying `is_valid`, `app_id`, and `user_id`), requests only `email,public_profile`, and **never** silently merges into an existing email account without prior authentication.

### D. SMS OTP — Twilio Verify v2
- **Official Docs & Pricing**: https://www.twilio.com/en-us/verify/pricing
- **Dashboard Steps**:
  1. Create a Twilio account and go to **Verify -> Services -> Create new**.
  2. Copy your Account SID, Auth Token, and Verify Service SID (`VA...`) into Render -> Environment:
     `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN`, `TWILIO_VERIFY_SERVICE_SID`.
- **Costs & Limits**: Twilio Verify charges **$0.05 per successful verification + per-country SMS channel fees** (e.g., ~$0.0083/SMS in the US; international SMS rates vary by country; failed/uncompleted SMS attempts still incur channel delivery fees). Free trial accounts have limits and only send to verified numbers until upgraded.

### E. AI Search Agent — OpenRouter + DeepSeek V4.1 Flash
- **Official Docs**:
  - https://openrouter.ai/docs/api_reference/overview
  - https://openrouter.ai/docs/api_reference/limits
  - https://openrouter.ai/deepseek/deepseek-v4.1-flash
- **Dashboard Steps**:
  1. Create an OpenRouter account and generate an API key (optionally set a credit cap on the key itself!).
  2. In Render -> Environment, set:
     - `NEXORA_AI_PROVIDER=openrouter`
     - `NEXORA_AI_API_KEY` (your OpenRouter key)
     - `NEXORA_AI_BASE_URL=https://openrouter.ai/api/v1`
     - `NEXORA_AI_MODEL=deepseek/deepseek-v4.1-flash:free` (or `deepseek/deepseek-v4.1-flash` if you explicitly set `NEXORA_AI_ALLOW_PAID_MODELS=true`)
- **Costs & Limits**:
  - `:free` models on OpenRouter are rate-limited evaluation routes (**50 requests/day** with < $10 purchased credits; **1,000 requests/day** with >= $10 purchased credits) and are not guaranteed to stay free forever.
  - `deepseek/deepseek-v4.1-flash` is a **paid** model ($0.05 / $0.48 per 1M input/output tokens as of December 2026). NEXORA blocks paid routes by default (`NEXORA_AI_ALLOW_PAID_MODELS=false`) so credits are never spent silently, and automatically falls back to local DB-grounded mode if rate-limited or offline.

---

## 4. Secret Hygiene Checklist

- Never paste API keys, database URLs, or JWT secrets into chat, Git commits, or frontend JavaScript.
- If a credential was ever exposed in a screenshot, commit, or chat, rotate it immediately in the provider's dashboard and update the value in **Render -> Environment**.

---

## 8. v6.4 Durable Storage, PostgreSQL Backup & Restore, and Import Center Setup

### A. Durable File Upload Storage (Surviving Redeploys)
By default, local container filesystems on Render (`local_ephemeral`) are wiped on restart or redeploy. To keep uploaded documents permanently:
1. **Option 1 — Render Persistent Disk (Simplest):**
   - In the Render Dashboard for your existing `nexora-os` service, attach a Persistent Disk mounted at `/var/data/nexora-uploads` (Note: Render Persistent Disks require a paid instance plan).
   - Set environment variable `NEXORA_UPLOAD_DIR=/var/data/nexora-uploads`.
   - Reference: https://render.com/docs/disks
2. **Option 2 — S3-Compatible Object Storage (Cloudflare R2 / AWS S3):**
   - Create a private bucket and set `S3_BUCKET`, `S3_REGION`, `S3_ENDPOINT_URL` (for R2), `AWS_ACCESS_KEY_ID`, and `AWS_SECRET_ACCESS_KEY` in Render Environment Variables.
   - Verify via `GET /api/admin/diagnostics` (owner/admin only) that `storage.durable` is `true`.

### B. PostgreSQL Backup & Restore Procedure
Always back up PostgreSQL before running major upgrades or merging production duplicates:
```bash
# 1. Create a compressed, restorable backup (run from a secure local machine with PostgreSQL client tools)
pg_dump "$DATABASE_URL" --format=custom --no-owner --no-privileges --file="nexora_backup_$(date +%Y%m%d_%H%M%S).dump"

# 2. Verify the archive contents before trusting it
pg_restore --list nexora_backup_YYYYMMDD_HHMMSS.dump | head -n 30

# 3. Restore to a staging/recovery database (NEVER run --clean against production without an approved maintenance window)
pg_restore --no-owner --no-privileges --dbname="$STAGING_DATABASE_URL" nexora_backup_YYYYMMDD_HHMMSS.dump
```
For uploaded files on a Render Persistent Disk, periodically archive `/var/data/nexora-uploads` (or sync your S3/R2 bucket to a versioned backup bucket).

### C. Bulk Import Center & OCR Dependencies
- **CSV, Excel (`.xlsx`), searchable PDF, and pasted text** work out of the box with the Python packages in `backend/requirements.txt` (`pypdf`, `openpyxl`, `Pillow`, `pytesseract`).
- **Scanned PDFs and JPG/PNG images (OCR)** require `tesseract-ocr` and `poppler-utils` (`pdftoppm`) on the server host. If those OS packages are not installed in your container image, the Import Center stays fully usable and clearly warns that OCR is unavailable on that server.
- **Security & Retention**: All uploads are validated by file extension allowlist, magic-byte signature, size/row caps, and malware scanning. Preview batches never write to business tables until you explicitly click **Confirm & Import**, and you can delete old import batches at any time from **Import History**.
