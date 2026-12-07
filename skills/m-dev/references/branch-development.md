# Branch setup and development

## Phase 2: Branch Setup

Detect the repo(s) affected by the ticket (from Phase 0.5). For each affected repo:

```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
[ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
source "$WS/scripts/workspace-env.sh"

REPO_NAME=$(basename <repo_path>)
BASE_BRANCH="master"; case "$REPO_NAME" in ${SPECIAL_REPO_PATTERNS// /|}) BASE_BRANCH="$SPECIAL_REPO_BASE";; esac

# Branch prefix from ticket context:
# feature/proj-XXX for new features
# fix/proj-XXX for bug fixes
BRANCH_NAME="feature/<TICKET_ID_LOWERCASE>"

git -C <repo_path> fetch origin
git -C <repo_path> checkout $BASE_BRANCH
git -C <repo_path> pull origin $BASE_BRANCH
git -C <repo_path> checkout -b $BRANCH_NAME
```

### Divergence check (always run before touching any code)

```bash
git -C <repo_path> fetch origin
git -C <repo_path> rev-list --count $BRANCH_NAME..origin/$BASE_BRANCH   # how far behind
git -C <repo_path> rev-list --count origin/$BASE_BRANCH..$BRANCH_NAME   # how far ahead
```

- If base is **> 10 commits ahead**: warn before proceeding.
  > "[Repo] tiene N commits adelante del branch. ¿Hacemos rebase antes de continuar?"
- If **≤ 10 commits ahead**: continue silently.

### Ticket transition to "In Progress"

Applied if the user confirmed it in `/m-dev-assess`. Skip if already In Progress or branch already existed.

```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
[ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
source "$WS/scripts/workspace-env.sh"
python3 "$PROJECTS_CLI" transition "<TICKET_ID>" "In Progress"
```

---

## Phase 3: Development

For a ticket that asks for a substantial UI design or visual quality change, load `skills/impeccable/SKILL.md` and follow the relevant design playbook from the affected frontend repo (not the harness root). For behavior-only frontend fixes, keep the repo's normal tests and review any detector findings on touched UI files; do not create PRODUCT.md or DESIGN.md in the harness root.

For unfamiliar code, locate symbols with `rg -n` and inspect only the relevant lines using `python3 "$WS/scripts/code_slice.py" <path> --line <n> --radius 25`; expand the range when the implementation needs more context.

Make focused, minimal changes — only what the ticket asks for.

- No refactoring, no extra comments, no docstrings unless explicitly requested.
- Follow existing patterns in the codebase.
- **Delegation is the default for bounded, verifiable work** (`/m-delegate`) — **decide it yourself, never ask the
  user whether to delegate**; just say in one line what went to Codex. Start of this phase: launch every
  item of the assessment's `delegation_plan` with `run_in_background` (one worktree each, `--base` = the
  ticket branch, `--ticket <ID>`, `--validate "<cmd>"`) and work on the design part meanwhile. Without an assessment, apply the
  same rule when you're about to: investigate a specific code question, implement a focused change
  with acceptance criteria, write tests for a clear contract, repeat an edit, or scaffold after an
  existing pattern. Use `route_task.py` in observation mode for each candidate, record Claude's choice,
  and include any `required_checks` in the brief. Pass its id via `--route-id` and session decisions via
  `--context`; delegate when the result is cheap to verify
  and the repo allows worktrees (checkouts that serve production do not). When each one
  returns: review, integrate, `delegate.py review <id> --verdict …`, cleanup. Report in one line per item.
  To locate or understand code during this phase, `delegate.py ask "<question>" --dir <worktree>` first
  (read-only Codex) instead of chained Reads or an `Explore` subagent.
- **Long work is split, never done by a single agent**: if the implementation is estimated above ~30 min (or
  `route_task.py` returns `split: true`), write an orchestration plan (subtasks ≤30 min, disjoint `scope`,
  explicit `deps`, `agent: auto`) and run `scripts/orchestrate.py run <plan>` (plan `base` = the ticket branch) with
  `run_in_background` — see "Tareas largas" in `/m-delegate`. Keep design decisions and the final review of
  the combined diff in Claude; bring `orch/<id>` into the ticket branch with `git merge --squash`.

**Architecture rules**: each affected repo's own `CLAUDE.md` (`projects/<repo>/CLAUDE.md`) is the
source of truth for its architecture, conventions, and gates — not a copy here. If Phase 0.5
(`/m-dev-assess`) ran this session, it's already loaded (its Section A.2 reads it explicitly and says to
internalize it before exploring). If this phase was reached directly — e.g. resuming with uncommitted
changes, which skips 0.5 — read the affected repo's `CLAUDE.md` now, don't rely on memory of it from a
prior session. A stale copy here has already drifted from the real rule once (`internal-platform/CLAUDE.md`
treats `PUT`/`DELETE` as legacy exceptions to avoid extending, not an absolute prohibition) — that's
exactly the failure mode duplicating it here produces.

Two build habits worth calling out explicitly, since they're easy to skip mid-edit rather than because
they're missing from each repo's own `CLAUDE.md`:
- Go (`backend-api`): run `go build ./...` after each logical change.
- internal-platform: run `make build` after any Backoffice change to rebuild static assets.

### Multi-project change order

If the ticket affects more than one repo, implement in this order:
1. **backend-api** (backend / source of truth) — business logic and API contracts first
2. **frontend-app** — can start once the API contract is defined, even if not deployed yet
3. **internal-platform** — independent product; no coupling with the other two

**API contract check:** If you modify an existing endpoint (path, method, request/response shape), grep the other repos:
```bash
grep -r "<endpoint_path>" projects/frontend-app/src/services/ 2>/dev/null
grep -r "<endpoint_path>" projects/internal-platform/ 2>/dev/null
```
If found, review and update the consumer before closing the backend phase.

### Worktrees for parallel multi-repo development

If the ticket requires simultaneous development in more than one repo, use `--worktree` (`-w`) to open each in an isolated git copy:
```bash
claude --worktree -C projects/backend-api/
claude --worktree -C projects/frontend-app/
```
Each worktree operates on an independent copy of the branch. Background agents (Ctrl+B) work normally within each session. (Codex: no direct equivalent for either — see `agent-context.md`'s Command Resolution Rules for the fallback.)

---

