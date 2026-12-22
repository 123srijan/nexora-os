# Production Deployment Checklist
- [ ] Founder approves provisional brand `Pravya Systems` and completes live domain + trademark check.
- [ ] Domain purchased at Cloudflare Registrar (`pravyasystems.com`).
- [ ] Oracle Cloud Free Tier account created and 2 OCPU / 12 GB Arm VM provisioned in home region.
- [ ] Strong `PRAVYA_JWT_SECRET`, `PRAVYA_SUPERADMIN_PASS`, and `POSTGRES_PASSWORD` set in `infra/.env`.
- [ ] DNS `A`/`CNAME` records pointed to OCI Public IP (`@`, `www`, `app`, `admin`).
- [ ] `docker compose up -d --build` verified and HTTPS SSL active via Caddy.
- [ ] Nightly `backup_db.sh` cron job tested and off-server backup copy verified.
- [ ] Legal review completed for Privacy Policy (DPDP Act 2023) & Terms before public launch.
