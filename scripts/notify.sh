#!/usr/bin/env bash
# Carga la configuración privada del workspace y envía un aviso del harness.
set -euo pipefail
WS="$(cd "$(dirname "$0")/.." && pwd -P)"
CFG="$WS"
[ -f "$CFG/config.sh" ] || CFG="$(python3 "$WS/scripts/live_ws.py" 2>/dev/null || echo "$WS")"
if [ -f "$CFG/config.sh" ]; then
  set -a
  . "$CFG/config.sh"
  set +a
fi
exec python3 "$WS/scripts/notify.py" "$@"
