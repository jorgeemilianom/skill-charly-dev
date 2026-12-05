---
name: m-dev-status
description: "Use /m-dev-status for read-only status of a ticket, all active tickets, an epic, or a sprint."
allowed-tools: Bash Read
---

# Dev Status — Read-Only Ticket State

Check status for: **$ARGUMENTS**

If `$ARGUMENTS` contains a ticket ID (`proj-XXX`), run the single-ticket check below. If empty or just
`status`, run the multi-ticket overview. If `epic <EPIC_KEY>`, run the epic health check. If `sprint`,
run the sprint health check.

> Before improvising a multi-step procedure, check `scripts/local/MANIFEST.json` — see `m-dev/references/local-scripting.md`. If the user corrects an in-progress approach, capture it immediately — see "Capture Corrections as They Happen" in `m-dev/SKILL.md`.

---

## Single ticket: `<TICKET_ID> status`

```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
[ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
source "$WS/scripts/workspace-env.sh"
cat $WS/memory/snapshots/<TICKET_ID>.json 2>/dev/null

for REPO in $REPOS; do
  BASE="master"; case "$REPO" in ${SPECIAL_REPO_PATTERNS// /|}) BASE="$SPECIAL_REPO_BASE";; esac
  git -C $WS/${PROJECTS_PREFIX}$REPO fetch origin -q 2>/dev/null
  BRANCH=$(git -C $WS/${PROJECTS_PREFIX}$REPO branch -a | grep -i "<TICKET_ID>" | head -1 | xargs)
  [ -n "$BRANCH" ] && echo "$REPO: $BRANCH" && git -C $WS/${PROJECTS_PREFIX}$REPO log $BASE..HEAD --oneline 2>/dev/null | head -3
done

gh pr list --search "<TICKET_ID>" --json state,url,title --state all 2>/dev/null | head -3

[ -f $WS/memory/tickets/<TICKET_ID>.json ] && echo "reflected: yes" || echo "reflected: no"
```

**Only if no snapshot was found above** (title/summary otherwise unknown), fetch it — this also gives
`worklog_total_seconds` for free, worth folding into the output line below, still no separate call for
just the title:
```bash
python3 "$PROJECTS_CLI" get "<TICKET_ID>"
```
Skip this call entirely when a snapshot already has the summary — this check is meant to stay fast.

Output format — exactly 6 lines, no markdown:
```
PROJ-XXX | <summary from snapshot or ticket title>
Repos: <which repos have an active branch>  |  PR: <url or "no creado">  |  Estado PR: <open|changes_requested|approved|merged|none>
Commits: <N commits total>  |  Cambios sin commitear: <yes/no>  |  Tiempo logueado: <from worklog_total_seconds if fetched, omit segment otherwise>
Próximo paso: <next_step from snapshot or inferred>
Última actualización: <snapshot_date or "sin snapshot">
```

**Próximo paso priority rule**: if `Estado PR` is `merged` and `reflected: no`, the next step is always
`cerrar con /m-dev-reflect <TICKET_ID> closing` — capturing the closing reflection (learnings, mistakes,
patterns) takes priority over branch cleanup, since cleanup can happen as part of that closing flow.
Only fall back to "limpiar branch local" once `reflected: yes`.

---

## Multi-ticket overview: `status` (no ticket ID)

```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
[ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
source "$WS/scripts/workspace-env.sh"

for REPO in $REPOS; do
  git -C $WS/${PROJECTS_PREFIX}$REPO branch -a 2>/dev/null | grep -oiE "(feature|fix)/${PROJECT_KEY_LOWER}-[0-9]+" | sort -u
done | sort -u
```

For each ticket found, check whether it was ever closed out:
```bash
[ -f $WS/memory/tickets/<TICKET_ID>.json ] && echo "reflected: yes" || echo "reflected: no"
```

Collect the rest (PR state, commit count) in parallel and output one line per ticket:
```
PROJ-XXX  <phase>  |  <N> commits  |  PR: <state or "sin PR">  |  <next_step — 5 words max>
```

**Próximo paso priority rule** (same as the single-ticket check): if the PR is merged and
`reflected: no`, `<next_step>` is `cerrar con /m-dev-reflect closing` — this takes priority over
"limpiar branch local". Sort merged-and-unreflected tickets to the **top** of the list — they're the
ones losing captured learnings the longer they sit, not just stale branches.

If no active branches: `"No hay branches activos de PROJ en este workspace."`

---

## Epic health: `epic <EPIC_KEY>`

Rolls up every ticket under an epic — `/m-dev-status <TICKET_ID>` only ever shows one ticket at a time,
this is the "is the epic actually on track" view nothing else provides.

```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
[ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
source "$WS/scripts/workspace-env.sh"

python3 "$PROJECTS_CLI" search --parent <EPIC_KEY> --order updated_desc --limit 200
```

(Each line is `KEY | estado | tipo | prioridad | asignado | upd YYYY-MM-DD | resumen`; the `upd` date
is what the staleness check below needs. `--json` adds `state_category` for the breakdown.)

From the results, compute: total count, breakdown by status category (Done / In Progress / To Do), and
flag any `In Progress` ticket whose `updated` field is more than 3 days old — that's a real signal
("started but stalled"), not a maybe.

```
Épica <EPIC_KEY> | <epic summary, from the epic issue itself if easy to fetch, otherwise omit>
Tickets: <N> total | Done: <X> | In Progress: <Y> | To Do: <Z>
Estancados (In Progress, sin actividad hace 3+ días): <lista de tickets, o "ninguno">
```

## Sprint health: `sprint`

```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
[ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
source "$WS/scripts/workspace-env.sh"

python3 "$PROJECTS_CLI" sprints --status active
```

If no active sprint: report that plainly and stop — not every project runs sprints continuously, this
isn't an error.

If there is one, get its issues and compute the same breakdown as the epic check:
```bash
python3 "$PROJECTS_CLI" search --sprint active --order updated_desc --limit 200
```

```
Sprint <name> | <N> días restantes (termina <end date>)
Tickets: <N> total | Done: <X> | In Progress: <Y> | To Do: <Z>
Sin actividad reciente (In Progress, 3+ días sin update): <lista, o "ninguno">
```
