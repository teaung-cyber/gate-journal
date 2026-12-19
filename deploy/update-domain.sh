#!/usr/bin/env bash
# 서버의 공인 IP로 https 주소(예: 3-38-1-2.sslip.io)를 정하고 Caddy(HTTPS) 설정을 맞춥니다.
# 내 도메인을 쓰려면 /etc/gate-journal-domain 파일에 도메인 한 줄을 적으세요.
set -euo pipefail
if [ -s /etc/gate-journal-domain ]; then
  HOST=$(tr -d '[:space:]' < /etc/gate-journal-domain)
else
  IP=$(curl -fsS --max-time 10 https://checkip.amazonaws.com | tr -d '[:space:]')
  [[ $IP =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]] || exit 0
  HOST="${IP//./-}.sslip.io"
fi
NEW="$HOST {
	encode gzip
	reverse_proxy 127.0.0.1:8765
}"
if [ "$(cat /etc/caddy/Caddyfile 2>/dev/null)" != "$NEW" ]; then
  printf '%s\n' "$NEW" > /etc/caddy/Caddyfile
  systemctl reload caddy 2>/dev/null || systemctl restart caddy
  echo "HTTPS host set: https://$HOST"
fi
echo "https://$HOST" > /opt/gate-journal/data/public_url
