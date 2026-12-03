#!/usr/bin/env bash
# Corre el colector de solo lectura contra los hosts del inventario y evalúa cada corrida.
#
#   run.sh <alias>|all [--cron]
#
# Lee memory/infra/inventory.json (lo arma /m-infra-clean en su primera corrida, a partir de
# Business/). Maneja hosts con auth `local`, `key` o `key-restricted`; el cron nunca toca passwords.
# Por host guarda en memory/infra/runs/<alias>/: <ts>.txt (salida cruda, ya redactada) y <ts>.json
# (hallazgos de evaluate.py, comparados contra la corrida anterior). Conserva las últimas 12.
# Al final actualiza memory/infra/last-run.json (lo lee /m-manager-digest) y, con --cron, avisa al
# transporte compartido del harness configurado en config.sh.
# La colección nunca modifica los hosts. Las claves restringidas ejecutan la copia instalada del colector.

set -u
HERE="$(cd "$(dirname "$0")" && pwd -P)"
WS="$(cd "$HERE/../.." && pwd -P)"
INV="$WS/memory/infra/inventory.json"
OUT="$WS/memory/infra/runs"
TARGET="${1:-}"; MODE="${2:-}"
[ -n "$TARGET" ] || { echo "uso: run.sh <alias>|all [--cron]" >&2; exit 2; }
[ -f "$INV" ] || { echo "falta $INV — correr /m-infra-clean para armar el inventario" >&2; exit 2; }

B64=$(base64 -w0 "$HERE/collect.sh")
REMOTE_CMD="echo $B64 | base64 -d | bash"
TS=$(date -u +%Y%m%dT%H%M%SZ)

python3 - "$INV" "$TARGET" <<'EOF' > /tmp/.m-infra-hosts.$$
import json, sys
inv = json.load(open(sys.argv[1]))
for h in inv.get("hosts", []):
    if h.get("scope") == "excluded" or h.get("os", "linux") != "linux":
        continue
    if sys.argv[2] not in ("all", h["alias"]):
        continue
    ports = ",".join(str(p) for p in h.get("expected_ports", [22, 80, 443]))
    print("\x1f".join([h["alias"], h.get("auth", ""), h.get("host", ""), str(h.get("port") or 22),
                     h.get("user", ""), h.get("key_path", ""), ports, str(h.get("max_backup_age_h", 26))]))
EOF

rc=0
ERRS="$(mktemp)"; MANUAL="$(mktemp)"
# Separador \x1f (no espacio en blanco): con tabs, `read` colapsa los campos vacíos y corre columnas.
while IFS=$'\x1f' read -r alias auth host port user key ports age; do
  dir="$OUT/$alias"; mkdir -p "$dir"; chmod 700 "$OUT" "$dir"
  raw="$dir/$TS.txt"
  case "$auth" in
    local) bash "$HERE/collect.sh" > "$raw" 2>/dev/null ;;
    key)
      case "$key" in /*) ;; *) key="$WS/$key" ;; esac
      timeout 300 ssh -n -i "$key" -p "$port" -o BatchMode=yes -o ConnectTimeout=15 \
        -o StrictHostKeyChecking=yes "$user@$host" "$REMOTE_CMD" > "$raw" 2>/dev/null ;;
    key-restricted)
      case "$key" in /*) ;; *) key="$WS/$key" ;; esac
      timeout 300 ssh -n -T -i "$key" -p "$port" -o BatchMode=yes -o ConnectTimeout=15 \
        -o StrictHostKeyChecking=yes "$user@$host" > "$raw" 2>/dev/null ;;
    *) echo "$alias: auth=$auth — solo corrida interactiva (/m-infra-clean $alias)"; echo "$alias" >> "$MANUAL"; continue ;;
  esac
  if ! grep -q '^### meta' "$raw"; then
    echo "$alias: ERROR — sin salida del colector (conexión o timeout)" | tee -a "$ERRS"; rm -f "$raw"; rc=1; continue
  fi
  chmod 600 "$raw"
  prev=$(ls -1 "$dir"/*.txt 2>/dev/null | grep -v "/$TS.txt$" | tail -1)
  if ! python3 "$HERE/evaluate.py" "$raw" ${prev:+"$prev"} --expected-ports "$ports" --max-backup-age-h "$age" > "$dir/$TS.json"; then
    echo "$alias: ERROR — evaluate.py falló (la corrida cruda queda en $raw)" | tee -a "$ERRS"; rm -f "$dir/$TS.json"; rc=1; continue
  fi
  chmod 600 "$dir/$TS.json"
  ls -1t "$dir"/*.txt | tail -n +13 | while read -r f; do rm -f "$f" "${f%.txt}.json"; done
  echo "$alias: OK ($(python3 -c "import json,sys;f=json.load(open(sys.argv[1]))['findings'];print(', '.join(f'{s}={sum(x[\"severity\"]==s for x in f)}' for s in ('alta','media','baja')))" "$dir/$TS.json"))"
done < /tmp/.m-infra-hosts.$$
rm -f /tmp/.m-infra-hosts.$$

# Resumen para /m-manager-digest (last-run.json) y payload del aviso (last-notify.json).
python3 "$HERE/summarize.py" "$WS/memory/infra" "$([ "$MODE" = --cron ] && echo cron || echo manual)" "$ERRS" "$MANUAL"
rm -f "$ERRS" "$MANUAL"

# Aviso de cada corrida del cron. El comando compartido carga config.sh (gitignored).
if [ "$MODE" = "--cron" ]; then
  "$WS/scripts/notify.sh" --payload-file "$WS/memory/infra/last-notify.json" || rc=1
fi
exit $rc
