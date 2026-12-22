#!/usr/bin/env bash
set -euo pipefail

echo "=== Pravya Systems v2 — Oracle Cloud Always Free Bootstrap ==="
sudo apt-get update -y
sudo apt-get install -y ca-certificates curl gnupg openssl ufw

if ! command -v docker >/dev/null 2>&1; then
  curl -fsSL https://get.docker.com | sudo sh
  sudo usermod -aG docker "$USER"
fi

# Open HTTP/HTTPS for Caddy automatic Let's Encrypt SSL
sudo ufw allow 22/tcp
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw --force enable

cd "$(dirname "$0")"
if [ ! -f .env ]; then
  JWT_SECRET=$(openssl rand -hex 32)
  DB_PASS=$(openssl rand -hex 16)
  ADMIN_PASS=$(openssl rand -base64 18)
  cp .env.example .env
  sed -i "s|CHANGE_ME_STRONG_RANDOM_64_HEX|$JWT_SECRET|g" .env
  sed -i "s|CHANGE_ME_DB_PASSWORD|$DB_PASS|g" .env
  sed -i "s|CHANGE_ME_ADMIN_PASSWORD|$ADMIN_PASS|g" .env
  echo "Generated fresh .env with random secrets. Save your admin password securely:"
  echo "PRAVYA_ADMIN_PASSWORD=$ADMIN_PASS"
fi

sudo docker compose up -d --build
echo "=== Deployment complete! Verify with: sudo docker compose ps ==="
