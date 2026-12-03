#!/usr/bin/env bash
# Carga la configuración privada del workspace y envía un aviso del harness.
set -euo pipefail
WS="$(cd "$(dirname "$0")/.." && pwd -P)"
if [ -f "$WS/config.sh" ]; then
  set -a
  . "$WS/config.sh"
  set +a
fi
exec python3 "$WS/scripts/notify.py" "$@"
