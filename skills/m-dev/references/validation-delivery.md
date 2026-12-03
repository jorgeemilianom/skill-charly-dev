# Validation and delivery

## Phase 4: Validation

Before committing, run the full validation suite for each affected repo.
For commands expected to print long build/test logs, use `python3 "$WS/scripts/tool_output.py" --max-chars 12000 -- <command>`. It preserves the command's exit code and keeps the start, end and diagnostic lines. If a failure needs omitted detail, rerun the smallest relevant command with a larger limit. Keep structured JSON commands untrimmed so the result stays parseable.

**backend-api:**
```bash
python3 "$WS/scripts/tool_output.py" --max-chars 12000 -- make -C projects/backend-api check   # fmt + vet + lint + test
```
If `check` target unavailable, fallback:
```bash
cd projects/backend-api
python3 "$WS/scripts/tool_output.py" --max-chars 12000 -- go test ./internal/core/... ./internal/adapters/primary/... -race -coverprofile=coverage.out
go tool cover -func=coverage.out
python3 "$WS/scripts/tool_output.py" --max-chars 12000 -- golangci-lint run
```
Coverage gate: **80% minimum** on `./internal/core/...` and `./internal/adapters/primary/...`.
If any package falls below 80%, list exactly which ones and their percentages — do not proceed until fixed.

**frontend-app:**
```bash
cd projects/frontend-app
python3 "$WS/scripts/tool_output.py" --max-chars 12000 -- npm run test
python3 "$WS/scripts/tool_output.py" --max-chars 12000 -- npm run lint
```

**internal-platform:**
```bash
python3 "$WS/scripts/tool_output.py" --max-chars 12000 -- make -C projects/internal-platform test
python3 "$WS/scripts/tool_output.py" --max-chars 12000 -- make -C projects/internal-platform build   # always rebuild after any Backoffice change
```

Fix any failures before moving on. Do not skip or work around failing tests.

**Contrast predictions with the evidence** (the cognitive protocol in `agent-context.md` ("Protocolo cognitivo")): if `/m-dev-assess` or development
registered predictions for this ticket (`python3 "$WS/scripts/cognition.py" status` lists pending ones)
and the validation run just settled one — e.g. "the integration tests pass on the first run" — evaluate
it now with the run as evidence (`memory_store.py cognitive evaluate`, see `/m-dev-reflect` 7.5). Don't
evaluate what the validation doesn't actually show; leave it pending.

Background mode for slow test suites: run with Ctrl+B and continue reviewing other files while tests run. (Codex: run sequentially instead — see `agent-context.md`.)

---

## Phase 5: Commit

### Step 1 — Pre-commit scan (blocking)

```bash
git diff --cached --unified=0   # if already staged
```

Flag and fix before proceeding:
- **Debug output**: `fmt.Println`, `console.log`, `var_dump`, `dd()`
- **TODO/FIXME without ticket**: not referencing a ticket
- **Dead code**: commented-out blocks of 3+ lines with no documentation purpose
- **Secrets or local config**: `.env` values, hardcoded tokens, local paths
- **internal-platform**: SQL without `business_id` scope

### Step 2 — Commit granularity check

Does the diff represent **one logical change**, or multiple concerns mixed?

If mixed (e.g. unrelated production files changed together, refactor mixed with feature), split and proceed immediately:
> "El diff mezcla [concern A] y [concern B] — voy a splitear en dos commits."

### Step 3 — Commit

Format: `<TICKET_ID> | <short description>`

Example: `proj-42 | add booking cancellation endpoint`

Rules:
- **NEVER** add `Co-Authored-By` lines.
- **NEVER** use conventional commit prefixes (`feat:`, `fix:`, `refactor:`).
- **NEVER amend a commit already pushed** — if correction needed after push, create a new commit.

---

## Phase 6: Push

- **Ask for explicit user authorization** before running `git push`.
- If branch has diverged from base, rebase (never merge):
  ```bash
  WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
  while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
  [ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
  source "$WS/scripts/workspace-env.sh"
  REPO_NAME=$(basename $(git rev-parse --show-toplevel))
  BASE="master"; case "$REPO_NAME" in ${SPECIAL_REPO_PATTERNS// /|}) BASE="$SPECIAL_REPO_BASE";; esac
  git fetch origin && git rebase origin/$BASE
  ```
- If conflicts, resolve and continue the rebase.
- Use `--force-with-lease` **only** after a rebase on top of origin base. Never to push an amended commit.

After push:
> "Push listo. ¿Guardo un checkpoint? (`/m-dev-reflect <TICKET_ID>`)"

---

## Phase 7: Pull Request

Delegated entirely to `/m-dev-pr`. Invoke it with the ticket ID:

```
/m-dev-pr <TICKET_ID>
```

`/m-dev-pr` will: run the pre-PR scan, build the PR body from test files and specs, create the PR against the correct base branch (`master` or `develop`), post a ticket comment, and run `/code-review ultra`.

---

## Phase 8: Review Handling

Delegated to `/m-dev-pr` with the `review` subcommand:

```
/m-dev-pr <TICKET_ID> review
```

`/m-dev-pr` will: record the review round in `memory/`, analyze each comment, implement fixes, re-run validation per repo, commit, and ask for push authorization.

---

