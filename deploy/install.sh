#!/usr/bin/env bash
# Gate 선물 매매일지 — Ubuntu 서버 설치 스크립트 (24.04 기준, root 로 실행)
#   JOURNAL_PASSWORD='로그인비밀번호' bash install.sh
# 다시 실행해도 안전합니다 (업데이트용으로도 사용).
set -euo pipefail
# 시작 스크립트(cloud-init)로 실행되면 HOME 이 비어 있음
export HOME="${HOME:-/root}"
export LANG=C.UTF-8

REPO="${JOURNAL_REPO:-https://github.com/teaung-cyber/gate-journal.git}"
BRANCH="${JOURNAL_BRANCH:-main}"
DIR=/opt/gate-journal
export DEBIAN_FRONTEND=noninteractive

echo "==> [1/6] Installing packages"
apt-get update -y
apt-get install -y python3-venv git curl caddy

echo "==> [2/6] Downloading code"
id journal >/dev/null 2>&1 || useradd --system --home-dir "$DIR" --shell /usr/sbin/nologin journal
GIT="git -c safe.directory=$DIR"
if [ -d "$DIR/.git" ]; then
  $GIT -C "$DIR" fetch --depth 1 origin "$BRANCH"
  $GIT -C "$DIR" reset --hard "origin/$BRANCH"
else
  git clone --depth 1 --branch "$BRANCH" "$REPO" "$DIR"
fi

echo "==> [3/6] Installing Python packages"
python3 -m venv "$DIR/.venv"
"$DIR/.venv/bin/pip" install -q --upgrade pip
"$DIR/.venv/bin/pip" install -q -r "$DIR/requirements.txt"
mkdir -p "$DIR/data"

echo "==> [4/6] Writing settings (.env)"
cd "$DIR"
JOURNAL_PASSWORD="${JOURNAL_PASSWORD:-}" "$DIR/.venv/bin/python" - <<'PY'
import os, secrets
from pathlib import Path
from app import auth, envfile

env = Path(".env")
cur = {}
if env.exists():
    for line in env.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            cur[k.strip()] = v.strip()

new = {}
if not cur.get("SESSION_SECRET"):
    new["SESSION_SECRET"] = secrets.token_hex(32)
if not cur.get("AUTO_SYNC_MINUTES"):
    new["AUTO_SYNC_MINUTES"] = "60"
if not cur.get("TIMEZONE"):
    new["TIMEZONE"] = "Asia/Seoul"
if not cur.get("APP_PASSWORD_HASH"):
    pw = os.environ.get("JOURNAL_PASSWORD", "")
    if not pw:
        pw = secrets.token_urlsafe(12)
        Path("data/initial-password.txt").write_text(pw + "\n")
        print("!! JOURNAL_PASSWORD missing - temporary password saved to data/initial-password.txt")
    new["APP_PASSWORD_HASH"] = auth.hash_password(pw)
if new:
    envfile.update(new)
print("settings:", ", ".join(new) or "unchanged")
PY
chown -R journal:journal "$DIR"
chmod 600 "$DIR/.env"

echo "==> [5/6] Registering services"
install -m 644 "$DIR/deploy/gate-journal.service" /etc/systemd/system/gate-journal.service
install -m 644 "$DIR/deploy/gate-journal-domain.service" /etc/systemd/system/gate-journal-domain.service
install -m 644 "$DIR/deploy/gate-journal-domain.timer" /etc/systemd/system/gate-journal-domain.timer
chmod +x "$DIR/deploy/"*.sh
systemctl daemon-reload
systemctl enable gate-journal.service gate-journal-domain.timer caddy
systemctl restart gate-journal.service
systemctl start gate-journal-domain.timer
"$DIR/deploy/update-domain.sh" || true

echo
echo "==> [6/6] DONE - install finished"
echo "URL: $(cat "$DIR/data/public_url" 2>/dev/null || echo '(set within 2 minutes after a static IP is attached)')"
