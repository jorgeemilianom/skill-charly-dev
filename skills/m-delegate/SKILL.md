---
name: m-delegate
description: "Use /m-delegate to run a bounded, verifiable task in an isolated worktree with Codex or Claude; review, integrate, and follow up on the result."
allowed-tools: Bash Read Edit
---

# Delegate — una IA le pasa trabajo a otra

Run for: **$ARGUMENTS**

Motor: `python3 $WS/scripts/delegate.py` (`-h` para todo). Corre el otro agente sin interacción, con un
contrato fijo (no commit/push/tickets/SSH/secretos, no salir del directorio, respuesta JSON con schema),
en un **worktree propio** (`worktrees/delegate-<id>`, rama `delegate/<id>`), y devuelve un reporte de
~8 líneas: estado, validación, diffstat. Todo queda en `memory/delegations/<id>/` (brief, eventos,
resultado, `diff.patch`, `meta.json`).

```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
```

## Atajo: `ask` (investigación read-only)

Para ubicar o entender código, el primer recurso — antes que leer archivos en cadena o lanzar un
subagente `Explore` (ambos gastan tokens de Claude):

```bash
python3 $WS/scripts/delegate.py ask "¿dónde se valida el token de refresh y qué pasa si expiró?" --dir projects/<repo>
```

Sin worktree ni brief: Codex `--effort low`, modo lectura, ~20-60 s. Devuelve la respuesta (≤3
oraciones) y hallazgos `ruta:línea — qué`; leer solo esas líneas para verificar lo que importa. Si la
respuesta no alcanza, `followup <id> --brief -` repregunta en la misma sesión sin recargar contexto.
Preguntas que dependen de la conversación con el usuario no sirven: el otro agente solo ve el repo.

## Cuándo delegar

La decisión es del agente: **nunca preguntarle al usuario si delegar** — decidir con este criterio y
informar en una línea qué se delegó. Solo se pregunta si el usuario pidió explícitamente no delegar.

En sesiones de Claude, evaluar esta opción al comenzar cada pedido de proyecto, no solo al llegar a
la fase de código. Delegar conviene cuando **el brief más la revisión son mucho más cortos que hacer
el trabajo en Claude** y el resultado **se verifica barato** (un comando de validación o un diff chico
de leer). Agrupar subtareas relacionadas en una corrida cuando comparten contexto; usar `followup`
para continuar la misma sesión de Codex si necesita una corrección.
Antes de una delegación candidata, registrar la propuesta con `scripts/route_task.py` (ver
`CLAUDE.md`). Es modo observación: la recomendación aporta razones e historial; Claude decide y
registra la elección con `route_task.py decide`. Si elige Codex, pasar el `route_id` a `delegate.py run`.

| Sí | No |
|---|---|
| Tests para código que ya existe (criterio: pasan + cubren X) | Diseño o decisiones abiertas — eso lo decide el delegante con el usuario |
| Implementación acotada con contrato y validación claros | Trabajo que requiere seguir conversando con el usuario durante la ejecución |
| Cambios mecánicos en muchos archivos (renombres, migrar una API, tipar) | Prod, infra remota, deploys, DB de dev compartida (`/m-manager-exec`) |
| Boilerplate con patrón existente (endpoint/módulo "como X") | Credenciales, tickets del backoffice, GitHub, push — nunca, ni en modo read |
| Investigación read-only en un repo grande ("¿dónde se calcula X?, ¿quién llama a Y?") | Tareas que requieren el contexto de la conversación con el usuario |
| Segunda opinión: revisar un diff buscando bugs (`--mode read`) | Algo que tomaría menos tokens hacer que explicar |
| Subtareas independientes de un ticket, en paralelo | Repos con reglas de "trabajar directo en el checkout" (prod/bind-mounts) |

Por defecto: **Codex** (`--agent codex`) — consume la cuota de OpenAI, no la de Claude. Desde Codex,
la dirección inversa es `--agent claude` (útil para una revisión con otro modelo). El modelo lo elige
`--tier` (ver abajo); no pasar `--model`/`--effort` salvo motivo concreto.

## Nivel de modelo: el más barato que alcanza

`scripts/model_policy.py` define tres niveles por agente (sin args imprime la tabla vigente; override
local en `scripts/local/model_tiers.json`):

| Nivel | Codex | Claude | Para |
|---|---|---|---|
| `light` | gpt-6-luna / low | haiku / low | mecánico, investigación de lectura, tests o cambios ≤10 min con validación |
| `standard` | gpt-6-sol / medium | sonnet / medium | implementación acotada con validación, revisión |
| `heavy` | gpt-6-astra / high | opus / high | riesgo alto, implementación >20 min o sin validación ejecutable |

- `delegate.py run --tier auto` (default) elige por `--task-kind`, `--mode`, `--estimated-minutes`,
  `--risk` y `--validation-cmd`/`--no-validation`; pasar esos datos para que acierte. `route_task.py`
  propone el mismo `tier`: usarlo.
- Si un agente+tipo+nivel acumula retrabajo (≥3 revisadas, <60 % aceptadas) auto sube un nivel.
- Si un resultado en `light` no alcanza, el reintento va un nivel arriba (`--tier standard`), no al mismo.
  `orchestrate.py` lo hace solo una vez por subtarea; `resume --retry` también sube salvo `--tier`.
- `delegate.py stats` muestra aceptación y tokens promedio por nivel: con eso se ajusta la tabla.
- Lo mismo dentro de la sesión de Claude Code: subagentes de búsqueda/lectura (Explore) con
  `model: "haiku"`, planificación o revisión con `sonnet`; opus solo para lo que lo justifique.

## Elegir agente y esfuerzo con datos

Antes de delegar, `python3 $WS/scripts/delegate.py stats` y `python3 $WS/scripts/evidence.py calibration`:
- tipo de tarea con veredictos `reworked`/`rejected` repetidos para un agente → no delegarlo (o cambiar de agente);
- tag/repo donde el delegante sobreestima (sesgo > +0.15) → delegar la parte mecánica pero revisar el diff completo;
- sin historial: `--tier auto` (ver "Nivel de modelo").
- Usar `stats` para comprobar el ahorro real: delegar reduce el contexto que Claude relee, pero una
  corrida larga de Codex también consume tokens. Si se repite el retrabajo, acotar mejor el brief o
  conservar esa parte en Claude.

## Flujo

1. **Handoff de contexto** (`--context <archivo>` cuando la sesión ya contiene decisiones o restricciones
   relevantes). El otro agente no ve esta conversación: transferí solo lo que cambia su decisión.
   Resumí hechos confirmados, decisiones ya tomadas,
   restricciones del usuario y estado actual del trabajo, con rutas o evidencia cuando corresponda.
   Separá hipótesis de hechos; no copies transcripts, secretos ni credenciales. El script guarda este
   resumen junto a la delegación y lo transmite igual en ambas direcciones (Claude ↔ Codex).
   En un `followup`, `--context` transmite únicamente lo nuevo desde el turno anterior.
2. **Brief** (en un archivo del scratchpad o por stdin). Corto y cerrado:
   ```
   Objetivo: <una oración>
   Contexto: <archivos/funciones clave con ruta; patrón a imitar ("como src/x/Foo.ts")>
   Criterios de aceptación: <verificables, uno por línea>
   Fuera de alcance: <lo que NO tiene que tocar>
   Validación: <comando exacto que tiene que pasar>
   ```
   En modo escritura, pasar siempre `--validate "<cmd>"`: el script lo agrega al brief y lo corre él
   mismo al terminar (`validación (script): OK|FALLA` en el reporte). Las 2 corridas con retrabajo del
   historial no tenían validación. Si no hay comando, armar uno barato (un `grep -c`, un lint, un script
   de verificación en el scratchpad) antes de delegar; sin eso, hacerlo a mano.
3. **Predicción** (protocolo cognitivo): una experiencia por delegación —
   `"action":"delegar a codex: <tarea>","prediction":"se acepta sin retrabajo","probability":<honesta>`,
   tags `["delegation","<agente>","<repo>"]` (el veredicto de `review` es la evidencia: evaluarla a mano en el paso 7). Ver `/m-dev-reflect` 7.5 para el formato.
4. **Correr**:
   ```bash
   python3 $WS/scripts/delegate.py run --repo projects/<repo> --base <rama del ticket u origin/<base>> \
     --brief <archivo> --validate "<cmd>" [--context <handoff.md>] [--agent codex] [--tier auto] \
     [--effort low] [--ticket <ID>] [--task-kind implementation] [--route-id <route_id>] [--mode read]
   ```
   - `--base` = la rama donde se va a integrar, para que el patch aplique limpio.
   - `--dir <worktree del ticket>` en vez de `--repo` si conviene que edite directo ahí (nunca un
     checkout de `projects/`: el script lo rechaza salvo `--allow-shared`).
   - Tareas largas o varias en paralelo: lanzarlas con `run_in_background` (una por worktree) y seguir
     con otra cosa; avisan al terminar.
   - Para medir ahorro en una muestra de tareas, anotar antes de correr una estimación honesta con
     `--claude-baseline-tokens <n>`; es una hipótesis, no ahorro medido.
5. **Revisar** — esto es lo que el delegante no puede saltear:
   - `status != done`, validación en FALLA o `open_questions`: decidir si alcanza con un `followup`
     (misma sesión del agente, no recarga contexto: `delegate.py followup <id> --brief -`) o si se
     termina a mano.
   - En investigación y revisión, pedir `findings` con ruta, línea, evidencia y confianza. Responder
     `open_questions` con un `followup` breve cuando el dato exista en el contexto de Claude.
   - Leer `diff.patch` (si es grande, al menos los archivos fuera del alcance esperado y los tests).
   - Con `--validate`, la línea `validación (script)` ya es la prueba independiente; sin él, correr la
     validación uno mismo en el worktree — el reporte del otro agente es un dato, no una prueba.
6. **Integrar** en la rama del ticket: `git -C <worktree-del-ticket> apply $WS/memory/delegations/<id>/diff.patch`
   (o `git merge --squash delegate/<id>`), revisar `git status`, y seguir el flujo normal de `/m-dev`
   (validación, commit con las reglas de siempre).
7. **Cerrar**: si el patch fue aceptado, integrarlo primero y usar
   `delegate.py review <id> --verdict accepted --integrated-in <checkout> --review-minutes <n>`.
   Si Claude conoce su consumo de la revisión, agregar `--claude-review-tokens <n>` para comparar
   contra la baseline estimada al iniciar la delegación.
   El script comprueba que el patch esté aplicado. Para un resultado sin patch, `--integrated-in` no
   hace falta. Si hubo retrabajo o rechazo, usar `review --verdict reworked|rejected --note "<por qué>"`.
   Evaluar la experiencia del paso 3 con esa evidencia. `review --verdict accepted` borra solo el
   worktree y su rama cuando verifica la integración (`--keep-worktree` para conservarlo); para un
   reworked/rejected, agregar `--discard` (motivo = `--note`) o correr después
   `delegate.py cleanup <id> --discard --reason <motivo>`. Nunca se borra un worktree cambiado después de
   review ni con ignorados no regenerables (node_modules, vendor y caches sí se van; un `.env` solo si es
   copia idéntica del checkout principal). Lo que quede viejo lo barre `worktree_gc.py` (abajo).

Al usuario, una línea por delegación: qué se delegó, a quién, resultado y si se integró.

## Tareas largas: dividir y repartir entre Codex y Claude

Una tarea estimada en más de ~30 min (o con `split: true` del router) no la hace una sola IA. Motor:
`python3 $WS/scripts/orchestrate.py` (`-h` para todo).

1. **Plan** (JSON en el scratchpad). Claude diseña la división; es la parte que no se delega:
   ```json
   {"title": "MSOF-123 alta de reservas", "ticket": "MSOF-123", "repo": "projects/backend-api",
    "base": "feature/MSOF-123", "context_file": "handoff.md", "validation": "make test",
    "cross_review": true,
    "tasks": [
      {"id": "dominio", "title": "entidad y repo", "brief": "Objetivo: ...", "scope": ["internal/domain/booking/"],
       "kind": "implementation", "estimated_minutes": 20, "validation": "go test ./internal/domain/..."},
      {"id": "http", "brief": "...", "scope": ["internal/http/booking/"], "deps": ["dominio"], "estimated_minutes": 20},
      {"id": "tests", "brief": "...", "scope": ["internal/http/booking/*_test.go"], "deps": ["http"], "kind": "tests"}
    ]}
   ```
   - Subtareas ≤30 min (`max_task_minutes`), cada una con brief cerrado (mismo formato que arriba).
   - `scope`: rutas que puede tocar. Las que corren en paralelo (sin `deps` entre sí) no pueden
     solaparse; si dos partes tocan el mismo archivo, ordenarlas con `deps` o redefinir el corte.
   - Cortar primero por **contrato**: si varias partes dependen de una interfaz/tipo, esa interfaz es
     una subtarea previa (o la escribe Claude antes de orquestar) y el resto depende de ella.
   - `tier: "auto"` (default) elige el nivel de modelo más barato que alcanza para cada subtarea.
   - `agent: "auto"` (default) reparte por carga estimada entre Codex y Claude, penalizando al agente
     con retrabajo repetido en ese tipo de tarea. Fijar `agent` solo con motivo; con 2+ subtareas el plan
     se rechaza si todo queda en un agente, salvo `"balance": false` + `"balance_reason"`.
   - `mode: "read"` para investigación en paralelo (no integra; resume hallazgos).
2. `orchestrate.py check <plan>` — muestra el reparto y avisos. Corregir hasta que pase.
3. `orchestrate.py run <plan> [--parallel 4] [--per-agent 2]` con `run_in_background` (avisa al
   terminar; no hacer polling). Mientras corre, Claude sigue con lo que no se delegó. El script:
   - lanza cada subtarea lista en su worktree (`delegate.py run`), escalonado y respetando dependencias;
     si un agente está saturado pasa la subtarea `auto` al otro;
   - si un agente falla por infraestructura (timeout, crash), reintenta una vez con el otro;
   - integra cada resultado `done` con validación OK y diff dentro del alcance en `orch/<id>` (un commit
     local por subtarea, worktree `worktrees/orch-<id>`); si no, la deja en `needs_review` y bloquea
     sus dependientes sin frenar el resto;
   - al final corre `validation` global y, con `cross_review`, una revisión en modo lectura del diff
     combinado por el agente que menos escribió.
4. **Subtareas trabadas**: `orchestrate.py status <id>`, revisar `delegate.py show <delegación> --diff`, y
   `orchestrate.py resume <id> --retry <task> [--agent X] [--note "..."]` · `--accept <task>` (revisada,
   integrar igual) · `--skip <task>` (Claude la resolvió a mano en el worktree de integración).
5. **Integrar**: revisar el diff completo (`git -C worktrees/orch-<id> diff <base>..HEAD`) y los hallazgos
   de la revisión cruzada, llevarlo a la rama del ticket con `git merge --squash orch/<id>`, validar ahí y
   cerrar con `orchestrate.py review <id> --integrated-in <checkout del ticket>` (registra el veredicto de
   cada delegación; las reintentadas o aceptadas a mano quedan como `reworked`). El mismo `review` borra
   los worktrees de las subtareas y `worktrees/orch-<id>` + la rama `orch/<id>` si su diff está aplicado en
   el checkout del ticket (`--keep-worktrees` para conservarlos).

Al usuario: una línea con el reparto (subtareas por agente), resultado y qué quedó para revisar.

**Worktrees viejos** (MSOF-814): `python3 scripts/worktree_gc.py` lista los worktrees de `worktrees/` sin
actividad hace >7 días que se pueden borrar sin perder trabajo (árbol limpio, sin commits propios o PR
mergeado, sin cron/contenedor/proceso que los use) y los que se conservan con su motivo; `--apply` borra.
Corre semanal dentro de `scripts/disk_maintenance.sh`.

## `stats`

`python3 $WS/scripts/delegate.py stats` — corridas, aceptadas sin retrabajo por tipo de tarea, duración,
input cacheado/sin caché, output y tiempo de revisión declarado. La baseline de Claude es solo una
estimación previa: no presentarla como ahorro real. Con veredictos acumulados, ajustar el criterio: si un tipo se rechaza seguido,
dejar de delegarlo (regla en memoria vía `memory_store.py add-rule --tags delegation`).
`python3 $WS/scripts/harness_eval.py build` arma un dataset privado a partir de delegaciones reales
revisadas; `run` mide la política de routing. Las etiquetas inferidas del veredicto son proxy, no
verdad causal. Usar `label <id> --expected codex|claude --reason ...` para juicios humanos;
`routes` muestra propuestas, decisiones y resultados de delegaciones vinculadas.

## Notas

- Codex corre con sandbox `workspace-write` (escribe solo dentro del worktree, con red para deps/tests),
  habilitado por el perfil AppArmor `/etc/apparmor.d/codex-bwrap` (la VPS tiene
  `kernel.apparmor_restrict_unprivileged_userns=1`). Si un update de Codex cambia la ruta de su `bwrap`
  y la delegación falla con `bwrap: ... Permission denied`, revisar la ruta del perfil;
  `DELEGATE_CODEX_SANDBOX=danger-full-access` es el escape temporal.
- Costo fijo de Codex: ~50-70k tokens de entrada por corrida (la mayoría cacheados) al cargar su
  contexto. Por eso no conviene delegar tareas de un par de líneas.
- `--mode read` verifica al final que el árbol quedó intacto y avisa si no.
