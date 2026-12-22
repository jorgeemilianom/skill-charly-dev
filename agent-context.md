# Contexto compartido para agentes

Este archivo es el adaptador compartido entre Claude Code y Codex para este workspace. Tratalo como el
punto de entrada estable para preferencias de usuario, ubicaciones de memoria, mapeos de skills, y
fallbacks entre herramientas. Claude Code no lee este archivo automáticamente (lee `CLAUDE.md`, que
trae un resumen del harness y le indica cuándo leer este) — es el punto de entrada de Codex, al que se
llega vía el `AGENTS.md` raíz.

## Orden de carga

1. Leer este archivo primero.
2. Leer el `CLAUDE.md` del workspace para la vista general de repos y convenciones, y
   `CLAUDE.local.md` si existe (Codex no resuelve el import `@CLAUDE.local.md`).
3. Correr `python3 scripts/session_context.py` y tomar su salida como contexto (en Claude lo hace el
   hook `SessionStart`; Codex no ejecuta los hooks de `.claude/settings.json`).
4. Leer `config.sh` para la identidad de proyecto/repos de este workspace (project key, repos, ramas base).
5. Si se está trabajando dentro de la subcarpeta de un repo, leer el `AGENTS.md` y/o `CLAUDE.md` local de ese repo.
6. Leer memoria específica de la tarea solo cuando la tarea toca esa área.

No copiar secretos de `~/.claude` u otro estado de Claude a archivos del proyecto. Si un helper ya
embebe credenciales, referenciar el path del helper en vez de duplicar la credencial.

## Preferencias del usuario

Las reglas transversales (sin `Co-Authored-By`, idioma, concisión, gates de confirmación) viven en
una sola fuente: la sección "Reglas transversales" de `CLAUDE.md`, que Claude carga automáticamente y
Codex lee en el paso 2 del orden de carga. No duplicarlas acá — si cambian, cambiarlas allá. Las
preferencias aprendidas por sesión están en `memory/user_profile.json` (en Claude, un hook
`SessionStart` inyecta un digest al arrancar; en Codex, el paso 3 del orden de carga).

- Mantener los términos técnicos en inglés cuando ese sea el término natural en el codebase.

> Agregá acá tus propias preferencias específicas del proyecto, o en `CLAUDE.local.md` si preferís
> mantener este archivo genérico (ej. una regla como "después de cualquier cambio de frontend, correr
> el paso de build antes de considerar el trabajo terminado" para un proyecto cuyo framework necesita
> un paso de compilación).

## Memoria del workspace

La memoria compartida de este workspace vive en `memory/` (raíz del workspace, gitignored, no por
repo). Es un dato compartido entre sesiones concurrentes y usuarios de OS, así que
tiene un único camino de escritura y uno de lectura:

| Script (`scripts/`) | Rol |
|---|---|
| `memory_store.py` | **Único camino de escritura.** Lock (`memory/.lock`), temp único + `os.replace`, validación de schema, ids `<TICKET>-r<n>` asignados bajo lock. Nunca reinicializa un archivo que existe pero no parsea: aborta con exit 2. `-h` lista los comandos (`add-rule`, `similar-rules`, `reinforce-rule`, `set-rule`, `upsert-pattern`, `add-decision`, `add-mistake`, `ticket-learning`, `write`, `validate`, `stats`, `backup`). Desde Python: `from memory_store import update_json, locked, write_json_atomic`. |
| `memory_query.py` | Lectura rankeada y con presupuesto: alcance (repo exacto > cliente/alias > tema > universal) × confianza × antigüedad + refuerzos + relevancia del texto de la tarea. `--detect "<path o texto>"` resuelve repos/clientes. |
| `memory_compile.py` | Regenera `memory/compiled/{repo,client}-<nombre>.md` y `universal.md` tras cada escritura. Derivado: no editar. |
| `context_hook.py` | Hooks `UserPromptSubmit`/`PostToolUse` de Claude: inyecta el digest compilado la primera vez que la sesión toca `projects/<repo>`/`worktrees/<repo>-…` o nombra un cliente. |
| `evidence.py` | Colector de evidencia (cron nocturno vía `nightly_learning.sh`): PRs, CI, retrabajo y reverts por ticket → `memory/evidence/`; evalúa solo las predicciones con tag `check:pr-clean`/`check:ci-green`/`check:no-revert`; calibración por tag (`calibration`), que el digest de arranque muestra cuando está sesgada. |
| `notify.sh` / `notify.py` | Avisos del harness por el canal configurado en `config.sh`. En esta instalación `evolution-direct` manda los avisos normales al grupo; las pruebas se envían al número personal con `--test-personal`. Para mensajes custom: `scripts/notify.sh --project Nombre --status success --message 'Texto'`; a un número puntual ("mandámelo a mi WhatsApp 549…"): `--to 549…` (directo, nunca al grupo); `--dry-run` permite revisar el payload. Los agentes pueden proponer o preparar avisos, pero enviar un mensaje externo requiere autorización del usuario salvo que ya esté incluida en la tarea. |
| `daily_summary.py` | Resume el chequeo de backups, el aprendizaje nocturno y la última corrida de infra. Sin flags imprime el resumen; `--send` lo envía por `notify.sh`. |
| `correction_miner.py` | Correcciones del usuario en transcripts de Claude y Codex (hook `SessionEnd` + cron) → `memory/corrections/inbox.jsonl` (se procesa en `/m-memory consolidate`; `list`/`mark`); efectividad de reglas en `memory/evidence/rule_stats.json` (inyectada vs. corregida igual). |
| `session_reflect.py` | Tres corridas diarias (09:00, 15:00 y 21:00 ART) que leen sesiones de Claude y Codex de forma incremental, verifican evidencia literal y guardan aprendizajes candidatos en `memory/reflections/`. Ver `docs/session-reflection.md`. |
| `context_guard.py` | Hook `UserPromptSubmit`: al cruzar 120k/180k/250k tokens de contexto (y después cada 100k) avisa y pide proponer checkpoint + `/clear` (o `/compact`). Red de seguridad de `CLAUDE_CODE_AUTO_COMPACT_WINDOW=250000` (`.claude/settings.json`), que hace compactar a Claude Code cerca de 250k aunque el modelo tenga ventana de 1M. La relectura del historial es ~70% del costo. |
| `autonomy_hook.py` | Hooks `UserPromptSubmit` + `Stop`: "avanza con todo" / "hasta prod" / "no dejes pendientes" deja una autorización de sesión (alcance dev/prod, vence a las 8 h; "no en prod"/"pará" la recorta). Mientras rige, recuerda en cada turno qué pasos no requieren OK y frena **una vez** el cierre de turno con "¿Avanzo?/¿Hago push…?". Bloqueos en `memory/evidence/autonomy.jsonl`. |
| `session_audit.py` | Auditoría mecánica de transcripts (cron nocturno) del workspace **y de sus worktrees hermanos** (corridas autónomas): pausas evitables, errores por clase con su remedio, comandos repetidos (candidatos a script), salidas grandes, sesiones pesadas, **secretos de Business/ visibles en transcripts** y **prompts recurrentes con corridas sin acción** → `memory/evidence/session_audit/<fecha>.md`. Reemplaza revisar sesiones con IA.. También mide lectura de código vs `delegate.py ask`. **Drill-down de una sesión: `session_audit.py --session <id>`** (las imágenes se cuentan aparte, no en chars; las corridas programadas cortadas por `run_precheck` en ≤1 llamada no cuentan como desperdicio) (pedidos, errores, compactaciones, salidas grandes, cierre) — usarlo en vez de escribir scripts ad hoc sobre los `.jsonl`. |
| `access.py` | Resolver de accesos: `find <cliente|ip|servicio>` (user@host:port + tipo de auth, nunca el secreto), `exec|get|put <query> -- …`, `pwfile`, `redact` (stdin sin secretos) y `scan` (detector de fugas). Antes de decir "no hay acceso" o "falta la contraseña", correr `find`. |
| `secret_guard.py` | Hook `PreToolUse` (Read/Bash): bloquea volcar un `credentials.md` al contexto, y cualquier otro archivo de `Business/` o `scripts/local/` que contenga un secreto conocido (hoy `Business/INFRA.md` y `Business/SoftControl/Agent.md`: el vector real de las fugas de 2026-12-07/09); deriva a `cat <archivo> \| python3 scripts/access.py redact`. `SECRET_GUARD=off` lo desactiva. |
| `site_check.py` | Recorre los links internos de un sitio (stdlib, sin IA) y reporta HTTP ≠ 200, páginas «sin resultados» y listados con 0 ítems, con el link de origen. Antes de dar por validado un cambio en una tienda/web (menú, categorías, «Ver todo», búsqueda): `python3 scripts/site_check.py https://<sitio>/ --depth 1` (exit 1 = problemas). Las capturas validan diseño; los links se validan con esto. |
| `sprint_triage.py` | Pre-chequeo sin IA de la corrida proactiva: TOMAR / COMENTAR / DEPLOYAR / bloqueado / sugerido, sprint vencido y huella del estado. Código 3 = nada accionable (cortar la corrida en 1 turno, sin repetir comentarios). |
| `live_ws.py` | Ruta del workspace vivo (con `config.sh`, `Business/`, `memory/`) desde un worktree; lo usan los scripts de arriba, `memory_store`/`session_context` (la memoria de una corrida en worktree es la canónica), `projects.py`, `notify.sh` y `workspace-env.sh`. |
| `client_match.py` | ¿De qué cliente es un mensaje pegado? Ranking mecánico contra `Business/<cliente>/` (ex-clientes excluidos); exit 3 = ambiguo → preguntar antes de crear ticket o entrar a una VPS. `run_precheck.py` lo corre solo cuando el prompt dice «mensaje de cliente». Uso manual: `python3 scripts/client_match.py --text "…"`. |
| `run_precheck.py` | Hook `UserPromptSubmit`: si el prompt es el de una corrida programada con pre-chequeo mecánico (tabla `PRECHECKS`; hoy la proactiva de sprint → `sprint_triage.py`), lo corre e inyecta la salida y qué hacer según el código. Exit 3 = cerrar en 1 turno. |
| `masajes_today.py` | Consulta read-only de `appointments_get_list` con la key de Masajes y fecha argentina; prepara el reporte diario de turnos y bloqueos para la corrida programada. `run_precheck.py` lo ejecuta con `--prepare`: inyecta el reporte y la ruta de un archivo privado para enviarlo en una llamada con `notify.sh --message-file <ruta> --test-personal` cuando el pedido autoriza WhatsApp. No redescubrir la API ni copiar el reporte a mano. |
| `read_nudge.py` | Hook `PostToolUse` (Read/Bash): al pasar ~40k chars de código leídos sin `delegate.py ask`, recuerda la regla de investigación read-only → Codex. Si una salida Bash supera 20k chars, sugiere una vez `--brief`, `code_slice.py` o `tool_output.py` para acotar la siguiente consulta. |
| `image_shrink.py` | Hook `PreToolUse` (Read): capturas png/jpg/webp de más de 250 KB se leen reducidas a ≤1280 px (Pillow vía `uv`). Original: `DISABLE_IMAGE_SHRINK=1`. |
| `tool_output.py` | Ejecuta comandos ruidosos con un límite de salida, conserva inicio/final/diagnósticos y propaga el exit code (`python3 scripts/tool_output.py --max-chars 12000 -- <comando>`). Si falta un detalle, repetir solo el comando específico con más límite. No usar sobre JSON que se deba parsear. |
| `code_slice.py` | Después de `rg -n`, muestra solo un rango numerado de código (`python3 scripts/code_slice.py <path> --line N --radius 25`), con límite de caracteres; rechaza archivos de credenciales y `.env`. |
| `token_report.py` | Resume uso por sesión, modelo, caché, thinking y ticket desde transcripts locales, deduplicando requests sin imprimir conversaciones. `--tickets` solo atribuye requests a un ticket si el prompt del usuario nombra un único `MSOF-…`; informa el resto como sin atribuir. `--compare 2026-11-20T21:48:12Z` usa la línea base anterior. |
| `context_inventory.py` | Auditoría read-only de bytes de instrucciones, descripciones de skills y nombres de MCP/plugins configurados, sin imprimir valores ni credenciales. Para contexto vivo, usar `/context all` en Claude Code. |
| `session_context.py` | Hook `SessionStart`: digest de perfil + reglas universales ≥ 0.8, digest del repo del `cwd`, avisos (archivo corrupto, consolidación vencida), backup diario. |
| `cognition_model.py` / `cognition.py` | Estado propio del agente (`memory/cognition.json`): esquema y operaciones (`memory_store.py cognitive <op>`, JSON por stdin) / lectura (`status`, `context`, `recall`, `metrics`, `tick`). Ver "Protocolo cognitivo" abajo y `docs/cognition.md`. |
| `self_model.py` | Puntos ciegos recurrentes: `--refresh` los guarda en `cognition.json`; `self_model.py <memdir>` sigue siendo la consulta histórica. |
| `delegate.py` | Delegación entre agentes (`/m-delegate`): corre Codex o Claude sin interacción en un worktree propio, con contrato y schema de respuesta; `run` (con `--validate` corre la validación él mismo)/`ask` (pregunta read-only sin worktree)/`followup`/`show`/`review`/`stats`/`cleanup`. Logs en `memory/delegations/`. |
| `orchestrate.py` | Divide una tarea larga en subtareas y las reparte entre Codex y Claude en paralelo (`/m-delegate` → "Tareas largas"): valida el plan (≤30 min por subtarea, alcances disjuntos, reparto balanceado), corre cada una con `delegate.py`, reintenta con el otro agente ante fallas, integra en `orch/<id>`, valida y pide revisión cruzada. `check`/`run`/`status`/`resume`/`review`. Logs en `memory/orchestrations/`. |
| `worktree_gc.py` | Limpieza de `worktrees/` (MSOF-814): dry-run por defecto, `--apply` borra solo worktrees sin actividad >7 días, limpios (las delegaciones cuentan como limpias si su cambio es el `diff.patch` guardado), sin commits propios o con PR mergeado, sin ignorados no regenerables y sin cron/contenedor/proceso que los use; el resto se lista con el motivo. |
| `disk_maintenance.sh` | Limpieza semanal de disco de la VPS (cron, MSOF-814): `worktree_gc.py --apply`, `docker builder prune --filter until=168h` + `docker image prune` (nunca `-a` ni volúmenes), `npm cache verify` (y `clean` si pasa 3 GB); avisa por `notify.sh` si `/` sigue ≥85%. `--dry-run` para ver sin tocar. |
| `model_policy.py` | Niveles de modelo por agente (`light`/`standard`/`heavy`) y elección del más barato que alcanza según tipo, tamaño, validación, riesgo e historial; lo usan `delegate.py --tier`, `route_task.py` y `orchestrate.py` (que sube de nivel ante un resultado insuficiente). Override en `scripts/local/model_tiers.json`. |
| `route_task.py` / `harness_eval.py` | Router en observación Claude↔Codex: propone y registra razones sin ejecutar; evalúa la política con delegaciones reales revisadas y etiquetas humanas/proxy separadas. Dataset privado en `memory/evals/`. |
| `memory_consolidate.py` / `memory_migrate.py` | Preparar la consolidación periódica (`/m-memory consolidate`) / upgrade idempotente del schema. |

**Nunca** escribir `memory/*.json` con `jq … > archivo`, `echo > archivo` ni `open(…, 'w')`.

Contenido:

- `global_rules.json` — reglas cross-ticket. Campos: `id`, `rule`, `type` (`avoid`/`prioritize`/`verify`),
  `tags`, `status` (`active`/`superseded`/`archived`), `confidence` (`≥0.8` = enfoque por defecto,
  `<0.4` = se omite), `source` (`live_correction` 0.9 = corrección directa del usuario, capturarla en
  el momento — ver "Capture Corrections as They Happen" en `skills/m-dev/SKILL.md`; `retrospective`
  0.6 = inferida en `/m-dev-reflect`), `created_at`, `last_seen`, `reinforced_count`.
- `patterns.json`, `decisions.json`, `mistakes.json` — aprendizajes cross-ticket de `/m-dev-reflect`.
- `user_profile.json` — modelo del **usuario** (preferencias). Su `self_model` es legado de solo lectura.
- `cognition.json` — modelo del **agente** (Charly): identidad, puntos ciegos, experiencias con
  predicción y evaluación, objetivos persistentes y creencias con evidencia. Un único documento para
  que las operaciones relacionadas sean transaccionales. Ver "Protocolo cognitivo".
- `tickets/<TICKET>.json` (resumen + aprendizajes de cierre) y `snapshots/<TICKET>.json` (checkpoint
  para retomar: fase, próximo paso, bloqueos) — propósitos distintos, por eso conviven;
  `assessments/<TICKET>.json`, `review_rounds/<TICKET>.json`.
- `epics.json`, `board.json`, `vps-config.json` — caches/config de `/m-dev-create`, `/m-dev-status`,
  `/m-dev-db-sync`. `infra/` — `/m-infra-clean`. `db-backups/` — dumps de `/m-dev-db-sync` (no es
  memoria: excluido de backups y digests).
- `tag_aliases.json` (opcional) — alias de tags: cliente → repos (se suma a los `client.md`),
  tag → repos, tema → palabras clave. `consolidation/last.json` — última consolidación.
- `.backups/` — `memory-<fecha>.tar.gz`, uno por día (automático), se guardan 14.

**Tags:** el nombre del repo (`backend-api`), el de la carpeta del cliente en `Business/`
(`AcmeCorp`) o un tema (`nginx`, `ci-cd`, `infra`, `docker`, `testing`, `workspace-environment`…).
Sin tags = universal.

### Dónde va cada cosa (cuatro lugares, sin solaparse)

| Tipo de conocimiento | Lugar |
|---|---|
| Regla de comportamiento del agente, cross-ticket, derivada de una corrección o un cierre | `memory/` vía `memory_store.py` (canónico para Claude y Codex) |
| Lección técnica durable de un repo concreto, que el equipo debería ver versionada | `projects/<repo>/ia-memory/` o el `CLAUDE.md` del repo (`/m-memory consolidate` propone promover reglas maduras ahí) |
| Conocimiento estable de un cliente (negocio, playbooks de infra, credenciales) | `Business/<cliente>/` |
| Auto-memoria de Claude (`~/.claude/projects/.../memory/`) | Solo identidad del usuario y punteros; una regla nueva va a `memory/`, no ahí. Legacy para Codex: `CLAUDE_MEMORY_INDEX` en `config.sh`. |

### Cómo llega la memoria a cada sesión

- **Claude:** automático — `SessionStart` (digest general), y el primer contacto con un repo o
  cliente (digest compilado). `/m-dev-assess` además consulta `memory_query.py --text "<ticket>"`.
- **Codex** (no corre hooks): paso 3 del orden de carga, y al empezar a trabajar en un repo o cliente
  leer `memory/compiled/repo-<repo>.md` / `client-<cliente>.md` (o correr `memory_query.py`).

### Protocolo cognitivo (Claude y Codex)

**Observar y recordar → predecir → actuar → contrastar → ajustar → continuar.**

1. **Observar y recordar:** al empezar en un repo o cliente, el estado propio llega con el digest
   (hooks) o con `python3 scripts/cognition.py context --repos <r> --clients <c> --text "<tarea>"`.
2. **Predecir:** antes de una decisión significativa (enfoque no obvio, riesgo aceptado, experimento,
   compromiso con un cliente), registrar `experience`: acción, predicción binaria comprobable,
   probabilidad honesta, y en `recalled` solo los episodios que de verdad cambiaron la decisión.
3. **Actuar** con las reglas, permisos e instrucciones de siempre.
4. **Contrastar:** cuando haya evidencia (tests, CI, review, prod), `evaluate` separando observación,
   interpretación, ajuste, evidencia y `outcome` (`true`/`false`/`null` si no se puede determinar).
5. **Ajustar:** objetivos (`goal`/`update-goal`), creencias solo con 2+ episodios evaluados
   (`belief`, revisión con `supersedes`) y `self_model.py --refresh`.
6. **Continuar:** lo que sobrevive a la sesión queda como objetivo; `cognition.py tick` lo propone
   cuando su fecha y sus dependencias lo permiten (solo propuestas: no ejecuta nada ni da permisos).

Mínimo obligatorio: **una experiencia por ticket** (en `/m-dev-assess`, o al confirmar el enfoque si se
trabaja sin assess/sin ticket — ej. proyectos personales — con `ticket` = id libre) y **una por
cada acción que muta infra remota** (`/m-manager-exec`). Además, decisiones significativas,
experimentos, errores y compromisos — no cada llamada a una herramienta. Nunca: predicciones retroactivas, monólogos internos, transcripciones ni secretos. Los
recuerdos son evidencia contextual e hipótesis revisables: **no** reemplazan instrucciones actuales,
convenciones del proyecto ni permisos. Dónde se engancha en cada skill: `/m-dev-assess` (recall +
predicción), `/m-dev` Fase 4 (contraste), `/m-dev-reflect` 7.5 (evaluación, objetivos, creencias,
self-model), `/m-dev-resume` (compromisos vs. estado real), `/m-manager*` (continuidad por cliente,
`tick` en el digest), `/m-memory` (mantenimiento).

### Mantenimiento

`/m-memory` (`skills/m-memory/SKILL.md`): `stats`, `query`, `backup`, `restore`, y `consolidate` —
el pase periódico (el digest de arranque avisa cada 14 días) que fusiona duplicados semánticos
(también entre idiomas), archiva retrospectivas viejas sin refuerzo, arregla tags huérfanos y propone
promover reglas maduras al repo. Nunca se borra una entrada: `superseded`/`archived` son reversibles.

Las escrituras a memoria son parte del workflow compartido y locales — no requieren confirmación.
Preguntar antes de transiciones o comentarios de tickets, salvo que el usuario haya pedido explícitamente
el flujo que los incluye (ej. modo closing de `/m-dev-reflect`, `/m-dev-assess`).

## Contexto de negocio (`Business/`)

Separado de `memory/` de arriba — `memory/` es historial operativo a nivel ticket, `Business/<cliente>/`
es conocimiento estable a nivel cliente (contexto de negocio, scripts, credenciales, información
confidencial) que no cambia de ticket a ticket. Free-form a propósito: sin schema obligatorio, las
skills simplemente leen los archivos que estén presentes. Un archivo de conveniencia opcional,
`client.md` (front-matter `repos:` / `project_key:` / `epic_key:`), le permite a `skills/m-dev-assess/SKILL.md` mapear
repos de `projects/` de vuelta a un cliente — se ofrece, nunca es obligatorio, y `/m-dev-assess` nunca
bloquea por su ausencia. Las credenciales nunca se piden en el chat:
`skills/m-manager-create/SKILL.md` deja un archivo placeholder en blanco para que el usuario lo
complete a mano. Solo `Business/README.md` está trackeado en git; el contenido real de cliente es
gitignored y las skills nunca asumen un layout de VCS en particular para eso (repo único, un repo por
cliente, o sin versionar).

## Adaptador compartido de skills

Las fuentes canónicas de las skills viven en `skills/`. Claude Code las descubre automáticamente vía
symlinks en `.claude/skills/<name>` → `../../skills/<name>` (commiteados a git, sin paso de
generación necesario) — sin config adicional del lado de Claude. Codex no tiene un auto-discovery
equivalente confiable, así que este archivo es el camino de resolución: cuando la intención del
usuario matchea una de las filas de abajo, leer directamente el `skills/<name>/SKILL.md`
correspondiente y ejecutar ese workflow con los argumentos del usuario como `$ARGUMENTS`.

| Intención del usuario | Fuente de la skill |
| --- | --- |
| Setup inicial / chequeo de credenciales y salud del entorno | `skills/m-dev-setup/SKILL.md` |
| Workflow completo de ticket (rama, desarrollo, validación, commit, push) | `skills/m-dev/SKILL.md` |
| Idea/requerimiento nuevo sin ticket todavía — spec + crear ticket en el gestor de proyectos | `skills/m-dev-create/SKILL.md` |
| Deep dive técnico / assessment antes de codear | `skills/m-dev-assess/SKILL.md` |
| Crear un PR o manejar comentarios de revisión | `skills/m-dev-pr/SKILL.md` |
| Snapshot / reflexión de cierre, persistir aprendizajes | `skills/m-dev-reflect/SKILL.md` |
| Retomar un ticket ya en curso | `skills/m-dev-resume/SKILL.md` |
| Revisar el PR de un compañero ("review <URL del PR>") | `skills/m-dev-review/SKILL.md` |
| Workflow de migración de DB (el repo que sea dueño de tus migraciones SQL) | `skills/m-dev-migration/SKILL.md` |
| Estado de solo lectura de ticket/workspace | `skills/m-dev-status/SKILL.md` |
| Traer un snapshot de la DB de producción | `skills/m-dev-db-sync/SKILL.md` |
| Bootstrap de `Business/<cliente>/` para un cliente nuevo | `skills/m-manager-create/SKILL.md` |
| Refrescar/mantener el `Business/<cliente>/` de un cliente existente | `skills/m-manager-update/SKILL.md` |
| Digest de solo lectura de estado/catch-up de cliente, propuestas | `skills/m-manager-status/SKILL.md` |
| Digest consolidado dev+clientes (fusión de m-dev-status + m-manager-status) | `skills/m-manager-digest/SKILL.md` |
| Ejecutar una tarea en la infraestructura remota de un cliente (SSH/VPS), sin repo local | `skills/m-manager-exec/SKILL.md` |
| Mantenimiento de la infra registrada: auditoría de logs/accesos/anomalías/vulnerabilidades/backups, fixes con OK, cron de relevamiento | `skills/m-infra-clean/SKILL.md` |
| Consultar o gestionar campañas, métricas y presupuestos de Meta Ads por proyecto | `skills/m-ads/SKILL.md` |
| Consultar o gestionar publicaciones, mensajes, comentarios y estadísticas orgánicas de Facebook e Instagram | `skills/m-social/SKILL.md` |
| Delegar una subtarea acotada y verificable a otro agente (Claude → Codex, o Codex → Claude con `--agent claude`) | `skills/m-delegate/SKILL.md` |
| Dividir una tarea larga y repartirla entre Codex y Claude en paralelo | `skills/m-delegate/SKILL.md` → "Tareas largas" (`scripts/orchestrate.py`) |
| Estado, consulta, backup/restore y consolidación periódica de la memoria del harness | `skills/m-memory/SKILL.md` |
| Diseñar, criticar, auditar o pulir una interfaz web o móvil; detectar patrones visuales deficientes | `skills/impeccable/SKILL.md` |
| Construir o rediseñar un sitio/landing de empresa con calidad de producción (copy, fotos reales, motion, gate en navegador) | `skills/design-taste-frontend/SKILL.md` |
| Investigar un bug, test que falla o comportamiento inesperado antes de proponer un fix (causa raíz primero) | `skills/systematic-debugging/SKILL.md` |
| Procesar comentarios de revisión de un PR propio: verificar cada uno contra el código antes de aplicarlo o rebatirlo (lo usa `/m-dev-pr review`) | `skills/receiving-code-review/SKILL.md` |
| Evaluar o ejecutar la actualización de versión de una tienda PrestaShop con el módulo autoupgrade (backup, checks, go/no-go) | `skills/prestashop-update/SKILL.md` |
| Conversar un requerimiento de cliente / listar clientes conocidos / rutear a cualquiera de las anteriores | `skills/m-manager/SKILL.md` |

Impeccable es una skill de terceros fijada en `skills/impeccable/UPSTREAM.md`. Al usarla para un producto, ejecutar su launcher desde el repo del frontend afectado para que `PRODUCT.md`, `DESIGN.md` y los scans pertenezcan a ese producto, no a la raíz del harness. Claude la descubre en `.claude/skills/`; Codex puede usar `.agents/skills/` o esta tabla. El detector automático se integra en `.claude/settings.json` y `.codex/hooks.json`.

tasteskill (`design-taste-frontend`) es otra skill de terceros, fijada en `skills/design-taste-frontend/UPSTREAM.md`. Complementa a Impeccable: Impeccable critica y pule UI existente; tasteskill construye sitios de empresa completos y los valida con su `gate.mjs` (hook Stop propio de la skill, solo activo mientras se usa). Ejecutarla desde el repo del frontend afectado; necesita Node 22+ y Chrome/Chromium (`CHROME_PATH`).

**Sumar o actualizar skills de terceros.** Buscar candidatas con `npx skills find <tema>` (no instala nada; desconfiar de los forks/clones con muchas instalaciones y preferir el repo del autor original). Nunca instalar ni actualizar skills del harness con `npx skills add`/`update`: copian código sin revisión y fuera de este esquema. Usar `scripts/skill_vendor.py`:
`review <owner/repo> [--skill N]` (reporte: licencia, tamaño, hooks, scripts, patrones riesgosos, hosts) → leer `SKILL.md` y los scripts marcados → `add … --yes` (copia en `skills/<name>/`, `UPSTREAM.md` con el commit, symlinks en los 4 directorios de agentes) → sumar fila en README y en esta tabla, y un test. `check` dice qué skills vendorizadas tienen commit nuevo; `update <name>` muestra el diff y la revisión, y solo reemplaza con `--yes`. Pedir OK al usuario antes de `add`/`update --yes`.

Las skills de terceros conservan su texto original: `systematic-debugging` nombra skills de superpowers que no están instaladas (`test-driven-development`, `verification-before-completion`); ignorar esas referencias. `prestashop-update` corre sobre tiendas en producción: sus GATE se suman a la regla de pedir OK antes de operaciones destructivas o de prod.

`skills/m-dev/SKILL.md` es el orquestador: cuando un pedido no matchea claramente ninguna de las otras
filas, empezar ahí — rutea al resto vía su propia tabla de dispatch (incluyendo un chequeo de
precondiciones que rutea a `skills/m-dev-setup/SKILL.md` cuando faltan credenciales/config).

`skills/m-manager/SKILL.md` es un orquestador separado para pedidos de capa de negocio — nunca crea o
edita código, tickets, o PRs por sí mismo, pero su Fase 2 (intake de requerimiento) puede
delegar un requerimiento de cliente hacia afuera: a `skills/m-dev/SKILL.md` (que rutea a
`m-dev-create` para crear el ticket) cuando necesita desarrollo local, o a
`skills/m-manager-exec/SKILL.md` cuando necesita ejecución en la infraestructura remota propia del
cliente en vez de un repo bajo `projects/`. `skills/m-dev-assess/SKILL.md` delega a
`skills/m-manager-create/SKILL.md` automáticamente la primera vez que se encuentra con un repo sin
asociación de cliente bajo `Business/`.

### Caja de herramientas de scripts locales

`scripts/local/` es una caja de herramientas creciente, gitignored, por proyecto, que las skills
`/m-dev-*` se escriben a sí mismas — scripts chicos que reemplazan re-derivar el mismo procedimiento
multi-paso (y re-gastar tokens en eso) en cada sesión. Antes de improvisar un procedimiento
multi-paso de shell/git/gh/jq, leer `scripts/local/MANIFEST.json` — puede que ya exista un script
para eso. Cuando te encuentres derivando un procedimiento determinístico y repetible que valga la pena
conservar, escribilo ahí y registralo en el manifest. Convención completa:
`skills/m-dev/references/local-scripting.md`.

### Reglas de resolución de comandos

- No tratar `/m-dev-*` como un slash command literal de Codex. Resolverlo como: leer el
  `skills/<name>/SKILL.md` correspondiente y ejecutar ese workflow con los argumentos dados.
- Cuando una skill delega en otra (ej. `/m-dev` → `/m-dev-assess`), detener la fase actual y seguir
  primero el archivo de la skill delegada, exactamente como dice.
- `$ARGUMENTS` en un archivo de skill significa los argumentos provistos por el usuario o por la
  delegación de la skill padre.
- Las mecánicas de UI/CLI de Claude que aparecen en los archivos de skills tienen fallbacks para
  Codex — esta lista es la tabla de traducción canónica; no volver a derivarla por skill, y
  extenderla acá (no localmente) cuando aparezca una nueva:
  - `/rename ...`: no-op en Codex; mantener el título pretendido en el resumen de trabajo si es útil.
  - `/recap`: resumir a partir del contexto disponible en su lugar.
  - `/loop`: tratar como una sola iteración salvo que se haya pedido explícitamente monitoreo continuo.
  - `Task(...)` / delegación a subagente: hacer el trabajo localmente salvo que el usuario pida explícitamente delegación en paralelo.
  - `/code-review ultra` (llamado después de crear el PR en `/m-dev-pr`; `/ultrareview` era el nombre
    viejo de lo mismo, ahora deprecado): esto lanza una revisión en la nube, facturada, exclusiva de
    Claude Code, que ni Codex ni siquiera un agente de Claude Code plano pueden disparar
    programáticamente. Hacer en su lugar un pase de code review normal de Codex, enfocado en bugs,
    regresiones, seguridad, y tests.
  - `Ctrl+B` (el atajo de ejecución en background de Claude Code, usado ej. en la Fase 4 de `/m-dev`
    para test suites lentas): sin equivalente en Codex — correr el paso lento secuencialmente, o
    avisarle al usuario que está corriendo para que pueda trabajar en otra cosa mientras espera.
  - `claude --worktree -C <path>` (usado en la Fase 3 de `/m-dev` para desarrollo paralelo
    multi-repo): sin flag equivalente directo en Codex. Si realmente hace falta trabajo simultáneo
    entre repos, o correr sesiones de Codex secuencialmente por repo, o armar vos mismo las copias
    aisladas primero con `git worktree add <path> <branch>` antes de arrancar Codex en cada una.
  - Hooks de `.claude/settings.json` (`SessionStart`, `UserPromptSubmit`, `PostToolUse`): Codex no los
    corre — ver "Cómo llega la memoria a cada sesión" arriba para el equivalente manual.

Preservar cada gate de seguridad escrito en los archivos de skills: preguntar antes de operaciones
destructivas, antes de pushes, antes de transiciones/comentarios de tickets, y antes de cualquier otro
cambio de estado externo — salvo que el usuario ya lo haya autorizado en la conversación actual.

## Gestor de proyectos (backoffice)

Los tickets viven en el módulo `m_projects` del backoffice CloudHubCorp, expuesto por MCP
(`PROJECTS_MCP_URL` en `config.sh`). Usar siempre el CLI `scripts/projects.py` (`$PROJECTS_CLI` tras
`source scripts/workspace-env.sh`); su salida ya viene recortada, no hace falta trim:

- `projects.py check` — valida endpoint y API key.
- `projects.py get <KEY> [<KEY> …]` — ticket(s) con comentarios, labels y transiciones, siempre JSON (`--json` se acepta y no cambia nada; `--full` suma el changelog). Varias keys = una lista en una sola llamada. `--brief` = texto compacto (estado, transiciones, links, descripción y últimos 3 comentarios recortados): usarlo en vez de `| python3 -c "json…"` para leer un ticket.
- `projects.py search [--parent EPIC] [--state X] [--category todo|in_progress|done] [--text T] [--sprint active] [--json]`
- `projects.py create --summary "..." --type task --parent <EPIC> --description-file f.md [--dry-run]`
- `projects.py update <KEY> [--add-labels x] [--description-file f.md] [--dry-run]`
- `projects.py transitions <KEY>` / `projects.py transition <KEY> "<estado>"`
- `projects.py comment <KEY> --body "..."` / `weblink <KEY> <URL> --title "..."` / `worklog <KEY> <min>`
- `projects.py sprints --status active`, `projects.py url <KEY>`, `projects.py tool <name> --args '<json>'`

Descripciones y comentarios en Markdown. Exit 0 ok, 1 error de la tool, 2 config faltante. La API key
se genera en el backoffice (Admin → MCP) y se guarda a mano en `~/.env.projects`
(`PROJECTS_MCP_KEY=...`, chmod 600) — nunca por el chat; si falta, `skills/m-dev-setup/SKILL.md` lo indica.

## Reglas de trabajo del workspace

- Este workspace contiene varios repos — ver `REPOS` en `config.sh`. Determinar el/los repo(s) afectado(s) antes de editar — ver `CLAUDE.md` para el mapa de arquitectura completo.
- Los repos que matchean `SPECIAL_REPO_PATTERNS` (en `config.sh`) usan `SPECIAL_REPO_BASE` como rama base; todo lo demás usa `master`.
- `/m-dev-db-sync` solo está configurado para los repos listados en `DB_SYNC_REPOS` en `config.sh` (vacío significa deshabilitado).

## Actualizar este adaptador

Si una sesión futura descubre una regla nueva y recurrente que debería afectar tanto a Claude como a
Codex, agregarla acá. Los detalles específicos de un ticket van en `memory/tickets/` o
`memory/snapshots/`, no acá.
