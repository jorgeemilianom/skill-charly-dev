#!/usr/bin/env bash
# charly-dev — configuración del proyecto
# Copiá este archivo a config.sh y completá tus valores.
# config.sh es gitignored — nunca lo commitees.

# ── Gestor de proyectos (m_projects del backoffice, vía MCP) ──
# Endpoint MCP del backoffice CloudHubCorp que expone las tools projects_*.
export PROJECTS_MCP_URL="https://your-backoffice.example.com/api/index.php/mcp"

# Base web del backoffice (links a <base>/Projects?issue=KEY).
export PROJECTS_WEB_URL="https://your-backoffice.example.com"

# Archivo con la API key MCP (línea PROJECTS_MCP_KEY=..., chmod 600). La key se genera en
# el backoffice (Admin → MCP) y se guarda a mano; nunca en este archivo ni por chat.
export PROJECTS_MCP_KEY_FILE="$HOME/.env.projects"

# Project key (mayúsculas). Usado en los IDs de issue y en las búsquedas.
export PROJECT_KEY="PROJ"

# Versión en minúsculas (usada en patrones de nombre de rama como feature/proj-42)
export PROJECT_KEY_LOWER="proj"

# ── Repositorios ─────────────────────────────
# Lista de nombres de directorio de repos, separados por espacio, en orden de
# implementación (primero = más fundacional / backend, último = más independiente)
export REPOS="backend-api frontend-app"

# Subcarpeta (relativa a la raíz del workspace) donde viven los repos, ej. "projects"
# si clonás los repos en <workspace>/projects/<repo> en vez de <workspace>/<repo>
# directamente. Dejar vacío para el layout plano (repos como hijos directos de la raíz).
export PROJECTS_SUBDIR=""

# Si algunos repos usan una rama base no estándar (ej. "develop" en vez de "master"),
# listalos acá como patrones glob separados por espacio (nombres exactos o con "*" al final).
# Dejar vacío si todos los repos usan "master".
export SPECIAL_REPO_PATTERNS=""
export SPECIAL_REPO_BASE="develop"

# ── Sync de DB (opcional) ─────────────────────
# Repos que soportan el subcomando "db-sync" (m-dev-db-sync/SKILL.md) —
# es decir, tienen un Makefile con targets de backup/import para traer un snapshot de prod.
# Dejar vacío para deshabilitar db-sync por completo.
export DB_SYNC_REPOS=""

# ── Adaptador cross-tool (opcional) ───────────
# Path al índice de auto-memoria de Claude Code de este proyecto (~/.claude/projects/<escaped-path>/memory/MEMORY.md).
# Referenciado desde agent-context.md como fallback legacy para que Codex también lo pueda ver. Dejar vacío para omitir.
export CLAUDE_MEMORY_INDEX=""

# ── Meta Ads ──────────────────────────────────
# IDs numéricos de cuentas, solo para resolver el proyecto; confirmar estado y acceso con el conector en cada sesión.
# Una variable por cuenta: META_ADS_ACCOUNT_<PROYECTO>_ID.
export META_ADS_ACCOUNT_EJEMPLO_ID=""

# ── Avisos del harness ───────────────────────
# Los usan scripts/notify.sh, /m-infra-clean y scripts/daily_summary.py --send.
# Las variables INFRA_NOTIFY_* antiguas siguen funcionando como fallback.
#   webhook       → POST JSON (project, status, commit, actor, message) a HARNESS_NOTIFY_WEBHOOK
#   evolution-bot → el texto llega por WhatsApp vía un bot n8n/Evolution API (endpoint + token del bot)
#   mcp-whatsapp  → agenda el WhatsApp con una herramienta MCP del backend (URL + API key + id del bot)
#   evolution-direct → envía por Evolution API a HARNESS_NOTIFY_PHONE usando una instancia conectada
HARNESS_NOTIFY_MODE=""
HARNESS_NOTIFY_EVO_URL=""         # ej. https://evolution.example.com
HARNESS_NOTIFY_EVO_KEY_FILE=""    # ruta privada a la API key, nunca el valor
HARNESS_NOTIFY_EVO_INSTANCE=""    # nombre exacto de la instancia conectada
HARNESS_NOTIFY_GROUP_JID=""       # grupo de avisos normales, formato ...@g.us
HARNESS_NOTIFY_GROUP_SUBJECT=""   # nombre exacto del grupo de deploys; se valida antes de enviar
HARNESS_NOTIFY_MCP_URL=""          # ej. https://tu-dominio.com/api/index.php/mcp/stream
HARNESS_NOTIFY_MCP_KEY=""          # API key MCP — cargarla a mano, nunca por el chat
HARNESS_NOTIFY_BOT_ID=""
HARNESS_NOTIFY_WEBHOOK=""
HARNESS_NOTIFY_BOT_ENDPOINT=""
HARNESS_NOTIFY_BOT_TOKEN=""
HARNESS_NOTIFY_BOT_INSTANCE=""
HARNESS_NOTIFY_BOT_SERVER_URL=""
HARNESS_NOTIFY_BOT_TEMPLATE=""    # opcional: JSON privado con el payload exacto del bot
HARNESS_NOTIFY_PHONE=""            # destinatario, formato internacional sin + (ej. 5493410000000)

# ── Notas ────────────────────────────────────
# Correr /m-dev-setup después de clonar (desde Claude Code o Codex, dentro de este repo) para
# scaffoldear este archivo interactivamente en vez de editarlo a mano — también chequea
# herramientas requeridas, acceso al gestor de proyectos, auth de GitHub, y que los REPOS estén clonados bajo
# projects/. Las skills leen este archivo directamente en runtime; no hay paso de instalación.
