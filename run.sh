#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo "→ создаю окружение…"
  python3 -m venv .venv
fi
source .venv/bin/activate

echo "→ ставлю зависимости…"
pip install -q -r requirements.txt

export PORT="${PORT:-8000}"

IP=$(hostname -I 2>/dev/null | awk '{print $1}')
echo
echo "  На компьютере:  http://localhost:$PORT"
[ -n "$IP" ] && echo "  С телефона в той же Wi-Fi:  http://$IP:$PORT"
echo

python3 server.py
