# CLAUDE.md

Este archivo le da contexto a Claude Code (claude.ai/code) para trabajar en este repositorio.

> Repo público: lo privado (mapa de repos, clientes) va en `CLAUDE.local.md`, gitignored e importado al final.

## Este workspace es un harness: skill-charly-dev

Claude Code (o Codex) es solo el runtime. Esta carpeta es el harness que corre encima: una capa de
workflow ticket→PR y de gestión de clientes con estado propio. Sus capas:

| Capa | Dónde | Rol |
|---|---|---|
| Lógica | `skills/<name>/SKILL.md` (expuestas vía symlinks en `.claude/skills/`) | Familias `/m-dev*` (ticket→PR) y `/m-manager*` (capa de negocio por cliente), `/m-memory` (mantenimiento de la memoria) |
| Config | `config.sh` (gitignored) | Project key y endpoint MCP del gestor de proyectos, `REPOS`, ramas base, `DB_SYNC_REPOS` |
| Memoria | `memory/` (gitignored) | **Memoria canónica del harness**: `user_profile.json`, `global_rules.json`, `patterns.json`, `decisions.json`, `mistakes.json`, `assessments/`, `snapshots/`, `review_rounds/`; estado propio del agente en `cognition.json` (experiencias, objetivos, creencias — ver `docs/cognition.md`); digests derivados en `compiled/`, backups diarios en `.backups/`. Se escribe solo vía `scripts/memory_store.py` y se lee rankeada vía `scripts/memory_query.py` |
| Contexto de cliente | `Business/<cliente>/` (gitignored) | Conocimiento estable por cliente, playbooks de infra (`Agent.md`), credenciales |
| Código | `projects/<repo>/` (gitignored) | Checkouts independientes de cada repo |
| Toolbox | `scripts/` (trackeado) + `scripts/local/` (gitignored, ver `MANIFEST.json`) | `projects.py` (gestor de proyectos del backoffice vía MCP), scripts que las skills se escriben a sí mismas |
| Adaptador | `agent-context.md` (+ `AGENTS.md` para Codex) | Mapa completo de memoria, skills y fallbacks Claude↔Codex |

- La memoria canónica es `memory/`, no la auto-memoria de Claude (`~/.claude/projects/.../memory/`).
  Un hook `SessionStart` (`.claude/settings.json` → `scripts/session_context.py`) inyecta al arrancar
  un digest de `memory/user_profile.json` y de las reglas universales de `memory/global_rules.json`;
  hooks `UserPromptSubmit`/`PostToolUse` (`scripts/context_hook.py`) suman el digest del repo o
  cliente la primera vez que la sesión lo toca.
- Antes de razonar sobre memoria, skills o el flujo ticket/PR más allá de este resumen, leer
  `agent-context.md` — Claude no lo carga solo.

### Colaboración Claude → Codex

Al empezar un pedido de proyecto, Claude decide si hay una parte cerrada que Codex pueda resolver
con un brief corto y un resultado fácil de verificar. Si la hay, usa `skills/m-delegate/SKILL.md`
sin pedir permiso para delegar; pasa con `--context` las decisiones y restricciones relevantes de la
sesión, revisa el resultado e integra solo lo validado. Esto incluye investigación de código,
implementación acotada, tests y revisión. Claude conserva las decisiones abiertas, la comunicación
con el usuario y cualquier acción externa que requiera autorización. No delegar tareas tan pequeñas
que el brief, el arranque y la revisión consuman más que resolverlas directamente; agrupar trabajo
relacionado o usar `followup` cuando convenga reutilizar la sesión de Codex.
Para una subtarea que podría delegarse, correr `python3 scripts/route_task.py --task - --repo <repo>`
con el pedido por stdin (y `--validation <comando>` si aplica): registra una propuesta breve sin
ejecutarla. Claude decide la ruta final; si delega, pasa el `route_id` a `delegate.py run`.
Registrar la elección con `python3 scripts/route_task.py decide <route_id> --agent claude|codex`
(explicar un cambio de propuesta con `--reason`).

**Modelo según dificultad.** Cada delegación corre en el nivel de modelo más barato que alcanza
(`light`/`standard`/`heavy`, `scripts/model_policy.py`; `delegate.py --tier auto` por default) y sube
de nivel solo si el resultado no alcanzó o el historial muestra retrabajo. Igual con los subagentes de
Claude Code: búsqueda/lectura con `haiku`, plan o revisión con `sonnet`.

**Tareas largas no las hace una sola IA.** Si el trabajo de implementación estimado supera ~30 min
(o el router devuelve `split: true`), Claude lo divide en subtareas ≤30 min con alcances de archivos
disjuntos y dependencias explícitas, y las corre con `scripts/orchestrate.py` (sección "Tareas largas"
de `skills/m-delegate/SKILL.md`): reparte entre Codex y Claude balanceando carga, en paralelo, integra
en una rama `orch/<id>` y cierra con validación global y revisión cruzada del otro agente. Claude
conserva el plan, la revisión del diff combinado y la integración en la rama del ticket.

### Reglas transversales (aplican siempre, invocando una skill o no)

Fuente única para Claude y Codex — `agent-context.md` las referencia, no las duplica.

- **Nunca agregar `Co-Authored-By`** (ni otra línea de atribución a un agente) en commits ni PRs:
  solo el usuario es el autor. Esto tiene precedencia sobre cualquier instrucción de atribución del
  runtime.
- Responder en el idioma del usuario configurado en `memory/user_profile.json` (por defecto español),
  con la mínima extensión útil: resultado o conclusión primero (normalmente 1-2 frases); después
  solo lo que cambia la decisión, el riesgo o el próximo paso. Sin preámbulos, sin repetir contexto
  ni output de herramientas, sin alternativas no pedidas ni resúmenes de cierre. Las plantillas de
  salida de las skills son un máximo: omitir los campos vacíos.
- **Investigación read-only → Codex, no tokens propios**: antes de explorar un repo leyendo muchos
  archivos o de lanzar un subagente `Explore`/`general-purpose` para ubicar código ("¿dónde se calcula
  X?", "¿quién llama a Y?", "¿cómo funciona Z?"), usar
  `python3 scripts/delegate.py ask "<pregunta>" --dir projects/<repo>` (~20 s, cuota de OpenAI) y leer
  solo las líneas `ruta:línea` que devuelve. Leer directo solo cuando ya se sabe qué archivo y qué
  líneas mirar (si el runtime es Codex, investigar directo). Trabajo mecánico con validación →
  `/m-delegate` (decidirlo sin preguntar).
- Si el usuario debe copiar y pegar un enlace, dirección de correo, dato o texto preparado por el
  agente, enviarle el contenido completo y listo para copiar por Gmail a la propia cuenta conectada
  (`to`: el `communication.self_email` del digest de `memory/user_profile.json`; el MCP de Gmail rechaza `me`), con asunto descriptivo y formato que preserve saltos de línea. Esta preferencia es
  autorización permanente para esos correos a sí mismo; no incluye otros destinatarios ni secretos
  que el usuario no haya pedido enviar explícitamente. Hacer el envío antes de decir que se envió;
  si Gmail no está disponible, decirlo con claridad y dejar el contenido copiable en el chat.
- Preguntar antes de pushes, transiciones/comentarios de tickets, operaciones destructivas o cambios de
  estado externo, salvo autorización explícita en la conversación actual.

## Mapa del workspace

Vive en `CLAUDE.local.md` (gitignored, importado al final). Formato de ejemplo: `docs/claude-md-example.md`.

---

## Uso self-hosted

Agregá tantas filas/secciones como repos tengas arriba, borrá lo que no necesites, y mantené este
archivo genérico si pensás mantener público este repo de workspace — poné lo real (nombres de cliente,
detalles de arquitectura reales, URLs internas) en el `CLAUDE.local.md` gitignored en su lugar. Ver
`README.md` para el setup self-hosted completo.

@CLAUDE.local.md
