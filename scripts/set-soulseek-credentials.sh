#!/usr/bin/env bash
# Load real Soulseek credentials into slskd.yml and enable the connection.
# The password is not echoed and does not land in the shell history.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
COMPOSE_DIR="${COMPOSE_DIR:-$(dirname "$SCRIPT_DIR")}"
CONFIG="${SLSKD_CONFIG_YML:-$COMPOSE_DIR/config/slskd/slskd.yml}"

[[ -f "$CONFIG" ]] || { echo "Missing $CONFIG (copy config/slskd/slskd.yml.example first)" >&2; exit 1; }

read -r -p "Soulseek username: " SLSK_USER
read -r -s -p "Soulseek password (hidden): " SLSK_PASS
echo

if [[ -z "$SLSK_USER" || -z "$SLSK_PASS" ]]; then
  echo "Username and password cannot be empty." >&2
  exit 1
fi

python3 - "$CONFIG" "$SLSK_USER" "$SLSK_PASS" <<'PY'
import re
import sys

path, user, password = sys.argv[1], sys.argv[2], sys.argv[3]
text = open(path).read()
text = re.sub(r"^  username:.*$", f"  username: {user}", text, count=1, flags=re.M)
text = re.sub(r"^  password:.*$", f"  password: {password}", text, count=1, flags=re.M)
# drop the no_connect flag so slskd logs in and starts sharing
text = re.sub(r"^flags:\n(?:  .*\n)+", "", text, flags=re.M)
open(path, "w").write(text)
PY
unset SLSK_PASS

echo "Credentials written to $CONFIG"
echo "Restarting slskd..."
docker compose -f "$COMPOSE_DIR/docker-compose.yml" restart slskd >/dev/null
sleep 10
docker logs --tail 20 slskd
