#!/usr/bin/env bash
# Mantenimiento semanal de disco de la VPS del harness (MSOF-814). Solo limpia lo regenerable:
#   1. worktrees viejos sin trabajo propio (scripts/worktree_gc.py --apply; los que tienen trabajo se listan)
#   2. build cache de docker sin uso hace >7 días y capas colgantes (nunca -a ni volúmenes)
#   3. cache de npm: npm cache verify y, si sigue por encima de NPM_CACHE_MAX_MB (3072), npm cache clean --force
# Al final, si / sigue por encima del umbral, avisa por notify.sh para revisar a mano.
#
# Uso: scripts/disk_maintenance.sh [--dry-run] [--threshold 85]
# Cron sugerido (domingos 05:10 ART, después de backups y rotación de logs):
#   10 5 * * 0 /usr/bin/flock -n /tmp/msoftia-disk-maintenance.lock /var/www/msoftia/scripts/disk_maintenance.sh >> /var/www/msoftia/memory/infra/disk-maintenance.log 2>&1 # harness: limpieza semanal de disco (MSOF-814)
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd -P)"
DRY=0
THRESHOLD=85
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY=1 ;;
    --threshold) THRESHOLD="$2"; shift ;;
    *) echo "argumento desconocido: $1" >&2; exit 2 ;;
  esac
  shift
done

used() { df --output=pcent / | tail -1 | tr -dc '0-9'; }
avail() { df -h --output=avail / | tail -1 | tr -d ' '; }
step() { echo "[$(date '+%F %T')] $*"; }

before="$(used)"
step "inicio: / al ${before}% ($(avail) libres)$([ $DRY = 1 ] && echo ' · dry-run')"

step "worktrees"
if [ $DRY = 1 ]; then
  python3 "$HERE/worktree_gc.py"
else
  python3 "$HERE/worktree_gc.py" --apply
fi

if command -v docker >/dev/null 2>&1; then
  step "docker"
  if [ $DRY = 1 ]; then
    docker system df
  else
    docker builder prune -f --filter until=168h | tail -1
    docker image prune -f | tail -1
  fi
fi

if command -v npm >/dev/null 2>&1; then
  cache="$(npm config get cache 2>/dev/null || echo "$HOME/.npm")/_cacache"
  mb() { du -sm "$cache" 2>/dev/null | cut -f1; }
  step "npm cache: $(mb) MB (tope ${NPM_CACHE_MAX_MB:-3072} MB)"
  if [ $DRY = 0 ]; then
    npm cache verify 2>&1 | grep -E 'garbage-collected|Cache verified' || true
    # Si sigue grande después de verificar, vaciarlo: es solo cache de descargas, el próximo install lo rearma.
    if [ "$(mb || echo 0)" -gt "${NPM_CACHE_MAX_MB:-3072}" ]; then
      npm cache clean --force && step "npm cache vaciado: $(mb) MB"
    fi
  fi
fi

after="$(used)"
step "fin: / al ${after}% ($(avail) libres), antes ${before}%"
if [ $DRY = 0 ] && [ "$after" -ge "$THRESHOLD" ]; then
  "$HERE/notify.sh" --project msoftia-vps --status failure \
    --message "Disco de / al ${after}% después de la limpieza semanal (umbral ${THRESHOLD}%): revisar worktrees conservados y docker system df (MSOF-814)." \
    || step "aviso: notify.sh falló"
fi
