# Ticket intake and assessment

### Entry point A — Ticket ID (full core loop)

**Step 0 — Load user profile (silent — adapt behavior, no output):**

```python
import json, os, subprocess

def workspace_root():
    try:
        g = subprocess.check_output(['git', 'rev-parse', '--show-toplevel'], text=True).strip()
    except Exception:
        g = os.getcwd()
    d = g
    while d and d != os.path.dirname(d):
        if os.path.exists(os.path.join(d, 'CLAUDE.md')) and os.path.exists(os.path.join(d, 'config.example.sh')):
            return d
        d = os.path.dirname(d)
    return g

WS = workspace_root()
try:
    profile = json.load(open(f'{WS}/memory/user_profile.json'))
except Exception:
    profile = {}
```

Apply the profile throughout this session:
- `communication.verbosity == concise` → keep responses tight, skip preamble
- `communication.confirmation_pace == fast` → don't over-explain before each action
- `workflow.typically_skips` → auto-proceed through those steps without asking
- `workflow.frequently_uses` → proactively suggest those subcommands when relevant
- `vocabulary.preferred_terms` → use the user's own words
- `technical.recurring_decisions` → surface them as the default option when the same choice arises
- `self_model.top_blind_spots` — recurring mistakes verified across 2+ distinct tickets (not a
  single ticket's history, see `scripts/self_model.py`). Check each one against this ticket
  during Phase 0.5 (`/m-dev-assess` Section B already does this explicitly) and Phase 3
  development: if it applies, take the corrective action proactively — don't wait to be
  corrected the same way again.

**Step 1 — Read the ticket:**
```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
[ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
source "$WS/scripts/workspace-env.sh"
python3 "$PROJECTS_CLI" get "<TICKET_ID>"
```

**Step 2 — Rename session:** `/rename PROJ-XXX | <ticket summary>`

**Step 3 — Migration detection:** Scan ticket title and description for "migración", "migration", "DDL", "ALTER", "schema change", "data migration". If found:
> "Este ticket parece requerir un flujo de migración en backend-api. ¿Lo proceso con `/m-dev-migration`?"
If confirmed → invoke `/m-dev-migration <TICKET_ID>`, stop here.

**Step 4 — Check branch state** across all three repos:
```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
[ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
git -C $WS/projects/backend-api      fetch origin 2>/dev/null; git -C $WS/projects/backend-api      branch -a | grep -i "<TICKET_ID>"
git -C $WS/projects/frontend-app fetch origin 2>/dev/null; git -C $WS/projects/frontend-app branch -a | grep -i "<TICKET_ID>"
git -C $WS/projects/internal-platform       fetch origin 2>/dev/null; git -C $WS/projects/internal-platform       branch -a | grep -i "<TICKET_ID>"
```

Also check for a saved snapshot:
```bash
cat $WS/memory/snapshots/<TICKET_ID>.json 2>/dev/null
```
If snapshot exists, use it to fast-track context. Still run git/PR checks to verify it's not stale.

**Branch(es) exist (resuming):** For each repo with a matching branch, collect independently.
`<repo_path>` resolves to `$WS/projects/<repo-name>` (or `$WS/<repo-name>` if `PROJECTS_SUBDIR` is
empty in `config.sh`):
```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
[ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
source "$WS/scripts/workspace-env.sh"

# Detect base branch for this repo
REPO_NAME=$(basename <repo_path>)
BASE_BRANCH="master"; case "$REPO_NAME" in ${SPECIAL_REPO_PATTERNS// /|}) BASE_BRANCH="$SPECIAL_REPO_BASE";; esac

git -C <repo_path> log $BASE_BRANCH..HEAD --oneline
git -C <repo_path> status
gh pr list --head <branch> --json number,title,state,url,reviews,reviewRequests,comments
git -C <repo_path> rev-list HEAD..origin/$BASE_BRANCH --count   # drift check
```

Auto-proceed to the most logical phase based on state:
- Uncommitted changes or staged files → Phase 3 (development)
- Clean tree, no PR yet → Phase 6 (push)
- PR open with `CHANGES_REQUESTED` → `/m-dev-pr <TICKET_ID> review`
- PR open, no pending reviews → already at PR, monitor
- Only when next step is genuinely ambiguous: present state and ask

**No branch found (fresh start):** Proceed to Phase 0.5.

---

## Phase 0.5: Technical Deep Dive

**Applies to**: every fresh start and resumed branches before continuing development.

Delegated entirely to `/m-dev-assess`. Invoke it and follow its instructions:

```
/m-dev-assess <TICKET_ID>
```

`/m-dev-assess` handles everything in **one combined confirmation**:
- Detects affected repos and does architecture-aware codebase exploration
- Loads `memory/` context (historical patterns, decisions, mistakes)
- Queries the epic in parallel
- Presents the **Technical Assessment** with confidence score and repo/layer breakdown
- **Fast path**: if confidence ≥ 0.9 and no open questions, presents a condensed confirmation
- In the same prompt: ticket completeness (if incomplete), ticket documentation, transition to In Progress

After the user replies once, proceed to Phase 2.

---

## Phase 1: Opportunistic Enrichment (applies throughout phases 0–8)

At any point, if relevant information is discovered that is **not already in the ticket** (root cause of a bug, impacted files, a design decision, a risk identified during testing), propose adding it:

> "Encontré información relevante que no está en el ticket: [description]. ¿La agrego?"

- **Always require explicit user confirmation** before updating the ticket.
- Use `projects.py comment` for findings discovered after development starts; use `projects.py update --description-file` for enriching the description before development.
- Comment format: short markdown (the backoffice renders it). Prefer "Label: value" lines and short lists; no long tables.

---

