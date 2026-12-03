---
name: m-dev-create
description: "Use /m-dev-create for a new idea without a ticket: define scope and spec with the user, find the epic, and create the ticket in the backoffice tracker."
allowed-tools: Bash Read Write
---

# Dev Create — Spec and File a New Ticket

> CUSTOMIZE: repo names (`backend-api`, `frontend-app`, `internal-platform`) below are illustrative —
> replace them with your own repos throughout this file.

Turn this idea into a filed ticket (backoffice tracker, `m_projects`): **$ARGUMENTS**

`$ARGUMENTS` is a freeform description — there is no ticket ID yet, that's what this skill produces.

> Before improvising a multi-step procedure, check `scripts/local/MANIFEST.json` — see `m-dev/references/local-scripting.md`. If the user corrects an in-progress approach, capture it immediately — see "Capture Corrections as They Happen" in `m-dev/SKILL.md`.

---

## Step 0 — Preconditions

`m-dev-create` is a common **first entry point** into a fresh clone — a freeform idea routes here directly
without going through `/m-dev`'s own precondition check first (Claude can match this skill straight from
its description; Codex resolves it the same way via `agent-context.md`). Run the same cheap check `/m-dev`
does before diving into a multi-step conversation that would otherwise fail deep in, at the ticket-creation step:

```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
[ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
[ -f "$WS/config.sh" ] && python3 "$WS/scripts/projects.py" check >/dev/null 2>&1 && echo OK || echo MISSING
```

If `MISSING`: "Faltan prerequisitos antes de crear el ticket (config o API key MCP del backoffice). ¿Corro
`/m-dev-setup` para revisar qué falta?" If confirmed, invoke `/m-dev-setup`, then resume with the original
`$ARGUMENTS` once it reports OK. (`gh auth` isn't required here — this skill doesn't touch GitHub — so
it's not part of this check, unlike `/m-dev`'s.)

## Role

Same technical-advisor stance as `/m-dev`: challenge vague or questionable scope before drafting the
spec, ask what's missing instead of guessing, and surface existing patterns/tickets that might already
cover this.

## Step 1 — Understand the request

Have a short back-and-forth to nail down:
- The actual problem or need (not just the proposed solution).
- Which repo(s) are affected — backend-api, frontend-app, internal-platform, or a combination.
- Rough acceptance criteria.
- Whether it's a Story, Bug, or Task.

Don't proceed to drafting until this is clear enough to write a real spec — ask, don't assume.

## Step 2 — Draft the spec together

Write the description in Markdown (the backoffice tracker stores and renders Markdown):

```
## Resumen
<one paragraph: what this is and why>

### Problema / Motivación
<what's broken or missing today>

### Alcance
<affected repo(s), what changes>

### Criterios de aceptación
- <criterion>
- <criterion>

### Fuera de alcance
<omit this section entirely if there's nothing to exclude>
```

Show the draft to the user and iterate until they approve it — do not create the ticket from a first
draft without confirmation.

## Step 3 — Resolve the epic

Read the cached epic list first:
```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
[ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
cat $WS/memory/epics.json 2>/dev/null
```

If it exists, show the cached epics for `PROJECT_KEY` (from `config.sh`) and ask the user to pick one
(or "ninguna").

If it's missing, or the user wants a refreshed list, or none of the cached epics fit, query the tracker and
rewrite the cache:
```bash
source "$WS/scripts/workspace-env.sh"
python3 "$PROJECTS_CLI" search --type epic --order created_desc --limit 200
```

Write it with `python3 $WS/scripts/memory_store.py write epics.json < <file>` (atomic, locked) — never
`> memory/epics.json` directly. Cache format — `$WS/memory/epics.json`, keyed by project so multiple
projects can share the file:
```json
{
  "<PROJECT_KEY>": {
    "PROJ-10": "Epic name",
    "PROJ-24": "Another epic name"
  },
  "updated_at": "<ISO date>"
}
```

## Step 4 — Confirm before creating

Show the final summary — type, project, summary, epic, full description — and get explicit
confirmation before touching the tracker.

## Step 5 — Create the ticket

Save the approved description to a temp file (avoids quoting problems), dry-run, then create.
`--parent` links the new Story/Task/Bug to the epic and keeps its type:

```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
[ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
source "$WS/scripts/workspace-env.sh"
python3 "$PROJECTS_CLI" create --summary "<summary>" --type <story|task|bug> --parent <EPIC_KEY> --description-file <desc.md> --dry-run
python3 "$PROJECTS_CLI" create --summary "<summary>" --type <story|task|bug> --parent <EPIC_KEY> --description-file <desc.md>
```

The output is `Creado <KEY> · <url>`. Optional: `--priority`, `--assignee me`, `--labels`, `--sprint active`.

## Step 6 — Report and offer to continue

Report the created ticket key and URL, then offer:
> "Ticket creado: `<TICKET_ID>`. ¿Arrancamos el desarrollo ahora? (`/m-dev <TICKET_ID>`)"
