#!/usr/bin/env bash
# Sourced once $WS is already known (source "$WS/scripts/workspace-env.sh") — loads config.sh
# and sets the derived vars most skill steps need. Safe to source even when a given step only
# needs one of the derived vars; both are cheap to compute.
# Fallback: si $WS no está seteado (error frecuente: "/config.sh: No such file"), derivarlo de este archivo.
: "${WS:=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
# Worktree de corrida autónoma: config.sh/Business/projects/memory son gitignored y viven en el checkout
# principal; saltar ahí en vez de fallar con "config.sh: No such file".
[ -f "$WS/config.sh" ] || WS="$(python3 "$WS/scripts/live_ws.py" 2>/dev/null || echo "$WS")"
source "$WS/config.sh"
PROJECTS_CLI="$WS/scripts/projects.py"
PROJECTS_PREFIX="${PROJECTS_SUBDIR:+$PROJECTS_SUBDIR/}"
