# Assessment: context and exploration

## Section E — Historical Context (passive, from the ranked read above)

Extract from the ranked `memory/` results from Step 0 (already scoped and ranked — no need to
re-filter or second-guess relevance; `conf` shown there is the *effective* confidence, already
discounted for age):

1. **`memory/`** (primary): decisions, mistakes, patterns, global rules, ticket history.
2. **The repo's own knowledge**, listed under "Dónde más mirar" in its compiled digest
   (`memory/compiled/repo-<repo>.md`): its `CLAUDE.md`, its `ia-memory/` notes for the touched area,
   and `Business/<cliente>/`.
3. **`~/.claude/projects/`** (secondary, Claude only): style preferences and authorization rules.

Feed findings into the **Memory context** section of the Technical Assessment, grouped by confidence
(rules only — `patterns`/`decisions` don't carry a directive confidence, present them as-is):
- **`confidence ≥ 0.8`** → present as the default approach to take unless the user says otherwise.
- **`0.5 ≤ confidence < 0.8`** → present as a consideration/suggestion, not a default.
- **`confidence < 0.4`** → omit entirely, too weak a signal to surface.

**`decisions.json` entries with `outcome: "failure"` or `score < 0.4` always go in the 🔴 Errores
previos bucket below, never the optional 📋 one — this isn't discretionary.** `m-dev-reflect` computes
that score carefully at closing time specifically so a failed approach doesn't get tried again; folding
it into the same catch-all bucket as routine successful decisions (score shown, no distinct treatment)
was silently discarding the one signal most worth surfacing. Higher-scoring decisions stay in 📋 as
before, cited only when relevant.

Cite origin ticket when relevant: `"En PROJ-XXX se adoptó el mismo patrón y funcionó / falló porque [razón]"`. If nothing is applicable after filtering, continue silently — except the failed-decisions rule above, which is never silent when a match exists.

---

## Section F — Epic Context (passive, from Step 0)

Use the epic key extracted in Step 0. If no epic, skip silently.

```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
[ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
source "$WS/scripts/workspace-env.sh"
python3 "$PROJECTS_CLI" search --parent <EPIC_KEY> --order priority_desc --limit 50
```

| Status | Include when |
|--------|-------------|
| **In Progress** | Always |
| **Done** | Only if closed in the last 60 days |
| **To Do** | Next 3–5 by priority, only if description mentions same module/endpoint/entity |

Cross-reference against Section B findings.

---

## Section A — Repo Detection + Architecture Context

### A.1 — Detect affected repos

Already done in Step 0 (needed there to filter the memory read) — reuse that result, don't redetect.
For reference, the table used:

> **CUSTOMIZE** — Replace the table below with your project's repos and their associated keywords.

| Keywords | Repo |
|---|---|
| API, endpoint, handler, use case, dominio, entidad, repositorio, Go, JWT, auth, migración SQL, booking, quinta, imagen | `backend-api` |
| Frontend, UI, componente, React, vista, página, formulario, ruta, JSX, Vite, CSS | `frontend-app` |
| CloudHub, módulo, tenant, backoffice, Astro, PHP, m_, negocio, multi-tenant | `internal-platform` |

If ambiguous or the ticket mentions multiple areas → mark all relevant repos as affected.

### A.1b — Business context association (generic — never hardcode a client name here)

For each repo detected in A.1, check whether it already has a client folder under `Business/`. This
is generic folder-scanning, the same regardless of which client/repo it's run for:

```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
[ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"

for REPO in <detected-repos>; do
  # 1. Exact-name convention: Business/<repo>/
  if [ -d "$WS/Business/$REPO" ]; then echo "MAPPED $REPO -> $REPO"; continue; fi
  # 2. Manifest scan: any Business/*/client.md listing this repo under `repos:`
  MATCH=$(grep -l "$REPO" $WS/Business/*/client.md 2>/dev/null | head -1)
  if [ -n "$MATCH" ]; then echo "MAPPED $REPO -> $(basename $(dirname "$MATCH"))"; continue; fi
  echo "UNMAPPED $REPO"
done
```

For each `UNMAPPED` repo (skip ones already mapped):
> "El repo `<REPO>` no tiene un cliente asociado en `Business/`. ¿A qué cliente pertenece? (uno existente o uno nuevo)"

If the user answers, invoke `/m-manager-create <cliente> <REPO>` and wait for it to finish (it handles
the interactive bootstrap — context, credentials placeholder, optional manifest) before resuming this
assessment. This association is a convenience for future sessions, **never a blocker for the current
ticket** — if the user wants to skip it for now, respect that and continue straight to A.2.

### A.2 — Read project context for each affected repo (in parallel)

> **CUSTOMIZE** — Replace the per-repo blocks below with your project's directory structure and architecture rules.

**For backend-api** (if affected):
```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
[ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
cat $WS/projects/backend-api/CLAUDE.md
cat $WS/projects/backend-api/Makefile
ls $WS/projects/backend-api/internal/core/domain/
ls $WS/projects/backend-api/internal/core/ports/repositories/
ls $WS/projects/backend-api/internal/core/ports/services/
ls $WS/projects/backend-api/internal/core/services/
ls $WS/projects/backend-api/internal/adapters/primary/http/handlers/
ls $WS/projects/backend-api/internal/adapters/secondary/mysql/
ls $WS/projects/backend-api/specs/features/ 2>/dev/null
cat $WS/projects/backend-api/spec_openapi/openapi.yaml 2>/dev/null | head -80
```
Architecture layers (dependencies flow inward): Adapters → Ports → Domain.
Coverage gate: 80% minimum on `./internal/core/...` and `./internal/adapters/primary/...`.
New domain errors: define in `errors.go`, add case in `mapError()`.

**For frontend-app** (if affected):
```bash
cat $WS/projects/frontend-app/CLAUDE.md
ls $WS/projects/frontend-app/src/features/
ls $WS/projects/frontend-app/src/services/
ls $WS/projects/frontend-app/src/components/
ls $WS/projects/frontend-app/src/pages/ 2>/dev/null
```
All API calls go through `src/services/apiClient.js` — never fetch directly from components.
Every new component needs a `.test.jsx` file alongside it.

**For internal-platform** (if affected):
```bash
cat $WS/projects/internal-platform/CLAUDE.md
cat $WS/projects/internal-platform/Makefile
ls $WS/projects/internal-platform/src/ 2>/dev/null
ls $WS/projects/internal-platform/api/ 2>/dev/null
ls $WS/projects/internal-platform/admin/src/ 2>/dev/null
```
Quick reminders (not exhaustive — `CLAUDE.md` above is the actual source, read it before trusting this line): always scope SQL with `business_id`; prefer GET/POST, treat existing PUT/DELETE routes as legacy, don't add new ones without updating CORS/proxy/cache/tests together; always run `make build` after Backoffice changes; branch flow is `feature/*` → `develop` → `master` (never push direct to master).

Internalize CLAUDE.md rules for each affected repo before any exploration — they override default patterns.

---

## Section B — Codebase Exploration (passive)

After locating a symbol with `rg -n`, read its bounded neighborhood with `python3 "$WS/scripts/code_slice.py" <path> --line <n> --radius 25`. Expand only when the surrounding contract is needed. Never use this helper for credentials or `.env` files.

**Check `memory/user_profile.json`'s `self_model.top_blind_spots` first** (loaded by `/m-dev`'s Step 0
if invoked through the core loop; read it directly here if `/m-dev-assess` was invoked standalone). Each
entry is a mistake verified across 2+ distinct past tickets, not a one-off — e.g. if a blind spot says
"type dynamic backend data as `any`, not `unknown`," and this ticket touches a store/type receiving
backend data, apply that directly instead of rediscovering it mid-implementation. Empty list is normal
early on — don't fabricate a match that isn't really there.

**Token budget — explore in a subagent, not in the main context.** Everything read here stays in the
session and is re-read on every later turn. When the exploration needs more than a handful of targeted
greps/reads (unfamiliar area, several repos, tracing a call chain), launch an `Explore` subagent (one per
repo, in parallel) with the ticket summary, the keywords and the reading order below, asking for a
compact answer: files and functions involved (path:line), existing patterns/utilities to reuse,
cross-project impact, and risks — no file dumps. Read directly only the 1-3 files whose exact content
the approach depends on. (Codex has no subagents: do the targeted reads sequentially.)

For each affected repo, run grep and git log in parallel. Use keywords from the ticket title/description.

**backend-api:**
```bash
grep -r "<keyword>" $WS/projects/backend-api/internal/ --include="*.go" -l
git -C $WS/projects/backend-api log --oneline --all --grep="<keyword>"
```
Then read: handler → use case interface (port) → service implementation → repository interface → MySQL implementation → tests.

**frontend-app:**
```bash
grep -r "<keyword>" $WS/projects/frontend-app/src/ --include="*.jsx" --include="*.js" -l
git -C $WS/projects/frontend-app log --oneline --all --grep="<keyword>"
```
Then read: feature component → hook → service call in apiClient.

**internal-platform:**
```bash
grep -r "<keyword>" $WS/projects/internal-platform/src/ --include="*.php" -l
grep -r "<keyword>" $WS/projects/internal-platform/admin/src/ --include="*.jsx" --include="*.astro" -l 2>/dev/null
git -C $WS/projects/internal-platform log --oneline --all --grep="<keyword>"
```
Always check `business_id` scope when reading any DB query. Flag if missing.

**Cross-project check** (always):
```bash
# If Api endpoint changes → check Frontend calls the same path
grep -r "<endpoint_path>" $WS/projects/frontend-app/src/services/ 2>/dev/null
grep -r "<endpoint_path>" $WS/projects/internal-platform/ 2>/dev/null
```

Surface cross-project impact if found.

---

