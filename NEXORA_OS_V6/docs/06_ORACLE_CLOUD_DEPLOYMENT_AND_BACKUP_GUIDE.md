# Oracle Cloud (OCI Always Free) Deployment & Backup Guide

## Verified 2026 Always Free Specs
- **Compute**: Ampere A1 Arm (`VM.Standard.A1.Flex`) — up to **2 OCPUs / 12 GB RAM** (1,500 OCPU-hrs & 9,000 GB-hrs/month free quota).
- **Storage**: 200 GB Block Volume + 20 GB Object Storage + 10 TB/month outbound transfer.
- **Note**: OCI requires a credit/debit card for identity verification and reclaims compute instances if CPU/RAM/Network stay under 20% for 7 consecutive days.

## Deployment Steps
1. Provision an Ubuntu 22.04/24.04 Arm instance on OCI and open ports `80` and `443` in the VCN Security List.
2. Clone or upload `nexora_os_v5` to `/opt/nexora`.
3. Create `.env` with strong secrets (`POSTGRES_PASSWORD`, `NEXORA_JWT_SECRET`, `N8N_PASSWORD`). Never commit `.env`.
4. Update `infra/Caddyfile` with your verified domain name for automatic HTTPS via Let's Encrypt.
5. Start the stack:
   ```bash
   docker compose -f infra/docker-compose.yml up -d --build
   ```
6. Verify PostgreSQL connection and migrations:
   ```bash
   curl https://your-domain.com/api/v5/status
   ```
   Confirm `"db_engine": "postgresql"` and `"migrations_applied"` lists both SQL migrations.
7. Schedule nightly backups via cron (`0 2 * * * /opt/nexora/infra/backup_db.sh`).
