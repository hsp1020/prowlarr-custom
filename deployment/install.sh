#!/usr/bin/env bash
set -Eeuo pipefail
[[ $EUID == 0 ]] || { echo "Run with sudo"; exit 1; }
repo=/home/ubuntu/prowlarr-custom
if [[ ! -d "$repo/.git" ]]; then
  git clone --depth 1 --branch main https://github.com/hsp1020/prowlarr-custom.git "$repo"
fi
[[ "$(git -C "$repo" remote get-url origin)" == "https://github.com/hsp1020/prowlarr-custom.git" ]]
bash "$repo/deployment/update.sh"
# Do not touch Jackett's cron/service until the addon cutover has been verified.
cat > /etc/cron.d/prowlarr-custom <<'CRON'
SHELL=/bin/bash
*/30 * * * * root /bin/bash /home/ubuntu/prowlarr-custom/deployment/update.sh >> /home/ubuntu/prowlarr/update.log 2>&1
CRON
chmod 644 /etc/cron.d/prowlarr-custom
# Public Cardigann definitions do not always emit a login-redirect hint;
# check actual current-root redirects once per 30 minutes as a fallback.
cat >> /etc/cron.d/prowlarr-custom <<'CRON'
17,47 * * * * root /usr/bin/python3 /home/ubuntu/prowlarr-custom/deployment/domain.py >> /home/ubuntu/prowlarr/domain.log 2>&1
CRON
cat > /etc/systemd/system/prowlarr-torrentzota.service <<'UNIT'
[Unit]
Description=Prowlarr Torrentzota URL Auto Fix
After=docker.service
Requires=docker.service
[Service]
Type=simple
ExecStart=/bin/bash /home/ubuntu/prowlarr-custom/deployment/watch-torrentzota.sh
Restart=always
RestartSec=10
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now prowlarr-torrentzota.service
