# Oracle Cloud Infrastructure (OCI) Deployment Guide (2026 Verified Limits)

> **CRITICAL 2026 UPDATE:** Oracle halved its Always Free Ampere A1 Arm allowance in June 2026. Always verify your tenancy console before provisioning.

## 1. Verified Always Free Tier Quotas (As of Dec 2026)
- **Ampere A1 Arm Compute (`VM.Standard.A1.Flex`):** **2 OCPUs and 12 GB RAM** (1,500 OCPU-hours & 9,000 GB-hours/month) — usable as 1 VM (2 OCPU / 12 GB) or 2 VMs. *(Out-of-capacity errors are common; retry or check Mumbai/Hyderabad home region.)*
- **AMD Micro Compute (`VM.Standard.E2.1.Micro`):** Up to 2 VMs (1/8 OCPU, 1 GB RAM each).
- **Block Volume Storage:** **200 GB total** (boot + block volumes combined; each VM boot volume uses ~47–50 GB) + 5 volume backups, **home region only**.
- **Object Storage:** **20 GB** + 50,000 API requests/month. *(Warning: If you exceed 20 GB when a Free Trial ends, Oracle deletes objects.)*
- **Outbound Data Transfer:** **10 TB/month**.
- **Identity Verification:** Credit card required at signup (prepaid/virtual cards rejected); not charged unless you upgrade or exceed limits.

## 2. Critical Pitfalls & Hidden Risks
1. **Idle Compute Reclamation:** Oracle may reclaim Always Free instances if over 7 days CPU (95th pct) < 20%, Network < 20%, and Memory < 20% (A1 shapes). Always maintain external off-Oracle database backups (`infra/backup_db.sh` -> synced to encrypted storage).
2. **Home Region Rule:** Creating block volumes outside your home region incurs regular charges.
3. **No Free Support SLA:** Always Free accounts use community forums only.

## 3. Step-by-Step Deployment (After Founder Approval)
1. Provision 1 Ubuntu 24.04 ARM VM (`VM.Standard.A1.Flex`, 2 OCPU, 12 GB RAM, 50 GB boot volume) in your home region.
2. **VCN Security List Ingress Rules:** Open ONLY TCP ports `22` (SSH restricted to your IP), `80` (HTTP -> HTTPS redirect), and `443` (HTTPS). Keep `5432` (PostgreSQL) and `8000` (FastAPI) **closed** to the public internet.
3. Install Docker + Docker Compose on the VM, clone your private GitHub repo, copy `infra/.env.example` to `infra/.env`, set strong secrets, and run:
   ```bash
   cd infra && docker compose up -d --build
   ```
4. Caddy automatically provisions Let's Encrypt SSL certificates for `pravyasystems.com`, `app.pravyasystems.com`, and `admin.pravyasystems.com`.
5. Schedule nightly backups via `crontab -e`:
   ```cron
   0 2 * * * /path/to/infra/backup_db.sh >> /var/log/pravya_backup.log 2>&1
   ```
