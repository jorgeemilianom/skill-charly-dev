---
name: m-dev-assess
description: "Use /m-dev-assess <ticket> for a technical assessment before coding: read the ticket, detect repos, inspect code and memory, then confirm the approach."
allowed-tools: Bash Read Write
---

# Assess — Technical Deep Dive

Run technical assessment for: **$ARGUMENTS**

Extract ticket ID (`proj-XXX`) from `$ARGUMENTS`. Normalize to uppercase: `PROJ-XXX`.

This skill performs the full pre-development analysis before any code is written. It produces a Technical Assessment that the user confirms **once** — that single confirmation also covers ticket documentation and transition to In Progress.

**Triggered by**: before starting development. Can also be invoked directly.

> Before improvising a multi-step procedure, check `scripts/local/MANIFEST.json` — see `m-dev/references/local-scripting.md`. If the user corrects an in-progress approach, capture it immediately — see "Capture Corrections as They Happen" in `m-dev/SKILL.md`.

---

Repo detection for Step 0 (replace these illustrative names in a configured workspace): API/Go/auth/migration → `backend-api`; React/UI/Vite → `frontend-app`; PHP/Astro/backoffice/tenant → `internal-platform`. When ambiguous, include every relevant repo. The full mapping and architecture guidance are in Section A.1 of the context reference.

## Step 0 — Parallel kickoff

**If the ticket JSON was already fetched earlier in this same session** (e.g. `/m-dev`'s Entry Point A
Step 1, right before delegating here) **reuse that response — do not call `projects.py get` again.**
This is the single most-repeated avoidable tracker round-trip in the whole skill family: a fresh `/m-dev
<TICKET_ID>` start used to fetch the same ticket 3 times (once in `/m-dev`, twice here) before this fix.
Only fetch fresh if this is a standalone invocation (`/m-dev-assess <TICKET_ID>` called directly) or the
earlier read is no longer in context.

Run the rest of the following **simultaneously** before doing anything else — #1 (or the reused JSON),
#2, and #3 are independent:

```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
[ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
source "$WS/scripts/workspace-env.sh"

# 1 — Read ticket from the backoffice tracker (skip and reuse if already fetched this session — see above)
TICKET_JSON=$(python3 "$PROJECTS_CLI" get "<TICKET_ID>")
echo "$TICKET_JSON"

# 2 — Check branch state across all sub-repos
for REPO in $REPOS; do
  git -C $WS/projects/$REPO fetch origin 2>/dev/null; git -C $WS/projects/$REPO branch -a | grep -i "<TICKET_ID>"
done

# 3 — Memory health + prior work on this ticket (read-only; missing files are fine — memory_store.py
#     creates them on first write, and never resets one that exists but doesn't parse)
python3 $WS/scripts/memory_store.py validate | tail -3
[ -f $WS/memory/assessments/<TICKET_ID>.json ] && cat $WS/memory/assessments/<TICKET_ID>.json
[ -f $WS/memory/tickets/<TICKET_ID>.json ] && cat $WS/memory/tickets/<TICKET_ID>.json
```

If `validate` reports an error, tell the user before continuing (memory writes at closing will
refuse to touch that file) — `/m-memory restore` covers the fix.

**Then**, once `TICKET_JSON` is in hand — extract the epic key from that **same** blob, no second API
call:

```bash
echo "$TICKET_JSON" | python3 -c "
import sys, json
d = json.load(sys.stdin)
epic = d.get('fields', {}).get('parent', {}).get('key') or d.get('fields', {}).get('customfield_10014')
print(epic or '')
" 2>/dev/null
```

**Detect affected repos now** (from the ticket title/description already in hand), using the quick
mapping above — do this as soon as the ticket JSON is available, don't wait for Section A.
This same detection is reused as-is when execution reaches Section A.1 later; no need to redo it.

**Ranked memory read** — once repos are detected, query `memory/` ranked and budgeted instead of
dumping every tag match (dumps get noisy and expensive as `memory/` grows). `memory_query.py` scores
each entry by scope match (exact repo > client/alias > topic > universal), confidence, recency and
reinforcement, plus word overlap with the ticket text, and stops at the budget. Client tags
(`AcmeCorp`) and topic tags (`nginx`, `ci-cd` — activated by keywords in `--text`) are resolved too,
which the old tag-equality filter silently missed:

```bash
python3 $WS/scripts/memory_query.py \
  --repos '<detected-repo-1>,<detected-repo-2>' \
  --clients '<Business/ client folder, if known>' \
  --text "<ticket summary + first lines of the description>" \
  --budget 8000
```

**Recall the agent's own experiences** before deciding (the cognitive protocol in `agent-context.md` ("Protocolo cognitivo")):

```bash
python3 $WS/scripts/cognition.py recall --repos '<repos>' --clients '<client>' --text "<ticket summary>" --limit 5
```

Each hit is an evaluated episode: what was tried, what was predicted, what happened, what to adjust.
Treat it as evidence to weigh, not an instruction — and note which ones actually change the approach
(their ids go into `recalled` below).

The hook in `.claude/settings.json` may already have injected the repo's compiled digest earlier in
the session — this query still runs, because `--text` re-ranks for this specific ticket and adds the
universal rules below 0.8 that the SessionStart digest leaves out.

Once all complete, determine:
- **Branch exists in any repo** → resumed branch. Skip sections E, F, A, B. Go to Section G.
- **No branch found** → fresh start. Continue below.

---

## Continue after Step 0

For a fresh branch, read [references/context-exploration.md](references/context-exploration.md) and follow Sections E, F, A, B; then read [references/decision-persistence.md](references/decision-persistence.md) from Section C onward. For a resumed branch, skip the context reference and read the decision reference starting at Section G, then follow its decision and persistence gates. Do not load a later reference before its phase.
