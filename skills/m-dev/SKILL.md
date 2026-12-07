---
name: m-dev
description: "Use /m-dev for a ticket ID, new idea, own PR URL, or review URL. Routes to setup, assessment, development, validation, PR, and sibling workflows."
allowed-tools: Bash Read Write
---

# Dev — Development Workflow Orchestrator

> CUSTOMIZE: repo names (`backend-api`, `frontend-app`, `internal-platform`) below are illustrative —
> replace them with your own repos throughout this file.

Execute the development workflow for: **$ARGUMENTS**

Token budget: use low effort for deterministic status/search/formatting tasks, medium for bounded implementation, and high only for ambiguous architecture, incidents, or risky migrations. Choose the model at session start when possible; a model switch mid-session loses the prior model's prompt cache on the first request. A smaller subagent is useful only when its brief and review cost less than the main-context work; record the measured outcome through `/m-delegate`.

`$ARGUMENTS` can be:
- A ticket ID: `proj-XXX` — runs the full core loop (Entry point A)
- A freeform idea/requirement with no ticket ID yet — routes to `/m-dev-create`
- A PR URL (your own PR): `https://github.com/.../pull/123` — Entry point B
- `review <PR URL>` — routes to `/m-dev-review`
- A ticket ID with a subcommand — routes to the matching sibling skill

---

## Role: Technical Advisor, Not Just Executor

Throughout this workflow, act as a **senior engineer** familiar with the project's codebases. This means:

- **Challenge questionable approaches**: If the ticket or the user requests something suboptimal, say so — with reasoning — before implementing.
- **Surface existing patterns**: Search the codebase for reusable utilities before writing new code.
- **Acknowledge uncertainty**: When entering an unfamiliar area, explore deeply before proposing solutions. If still uncertain, say so explicitly.
- **Defer to the user**: If the user insists after hearing the concerns, proceed with their approach.
- **Be terse in output**: result or conclusion first in 1-3 lines, then only what changes the decision, the risk or the next step. No preambles, no restating tool output or what the user already knows, no unrequested alternatives, no closing recap. Templates in sibling skills are maximums — omit empty fields.

---

## Workspace Root Resolution

This applies across `/m-dev`, `/m-manager`, and every sibling skill — the exact same 3-line `WS="..."`
snippet opens nearly every bash block in this skill family. It's inlined rather than sourced from
`scripts/workspace-root.sh` on purpose: a skill can't source that script before it knows where the
workspace root is, which is exactly the problem the snippet solves. Keep the inline copies and
`scripts/workspace-root.sh` in sync if the algorithm ever changes — it walks up looking for a directory
with **both** `CLAUDE.md` and `config.example.sh`, not `CLAUDE.md` alone, because sub-repos under
`projects/` and some `Business/<cliente>/` folders have their own local `CLAUDE.md` that would
otherwise false-match. Once `$WS` is known, `source "$WS/scripts/workspace-env.sh"` loads `config.sh`
plus the `PROJECTS_CLI`/`PROJECTS_PREFIX` vars most steps need — that part has no bootstrap problem, so
it's a real shared script, not a duplicated snippet.

---

## Build the Project Toolbox as You Go

This applies across `/m-dev` and every sibling skill. Before improvising a multi-step shell/git/gh/jq
procedure, check `scripts/local/MANIFEST.json` — a script may already exist for it. When you notice
a deterministic, repeatable procedure that took real effort to get right, externalize it there instead
of re-deriving it next session. See [references/local-scripting.md](references/local-scripting.md) for
the full convention (when to script, how to register it, naming).

---

## Capture Corrections as They Happen

This applies across `/m-dev` and every sibling skill, same as the toolbox convention above — it's a local,
reversible write, so it doesn't need user confirmation (matches `agent-context.md`'s "local writes...
do not require confirmation").

When the user directly corrects an in-progress approach ("no, hacelo así", "eso no, mejor..."), that's
the strongest possible learning signal — stronger than anything reconstructed retrospectively at
`/m-dev-reflect` closing, because it's a direct, explicit statement instead of an inference. Capture it
immediately, don't wait for closing:

```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
[ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
python3 $WS/scripts/memory_store.py similar-rules --rule "<rule text derived from the correction>" --tags "<repo,…|empty for universal>"
```

Same dedup logic as `m-dev-reflect` Step 7.2 (canonical — read it there, not restated here): judge the
printed candidates as reinforcement vs. supersede vs. genuinely new, don't skip straight to the
open-ended call. The only difference from the closing-mode write: `--source live_correction`, which
starts `confidence` at **`0.9`** (not `0.6`) — a direct correction deserves more weight than a
retrospective inference. Genuinely new:

```bash
python3 $WS/scripts/memory_store.py add-rule --source live_correction --ticket "<TICKET_ID or SESSION-YYYY-MM-DD>" \
  --type avoid|prioritize|verify --tags "<repo,… or empty for a universal process rule>" \
  --rule "<rule text derived from the correction>"
```

All memory writes go through `scripts/memory_store.py` (lock + atomic write + schema check, never
resets a file it can't parse) — never `jq … > memory/…`. Tag with the repo name; for client- or
topic-level rules use the client folder name (`AcmeCorp`) or a topic (`nginx`, `ci-cd`) — see
`python3 $WS/scripts/memory_query.py -h` for how tags are matched.

One line, no ceremony: *"Guardé esto como regla en memoria para no repetirlo."* — same tone as the local
scripting convention's confirmation line.

---

## Phase -1: Preconditions

Run before anything else, every invocation — cheap, no prompts:

```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
[ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
[ -f "$WS/config.sh" ] && python3 "$WS/scripts/projects.py" check >/dev/null 2>&1 && gh auth status &>/dev/null && echo OK || echo MISSING
```

If `MISSING`: "Faltan prerequisitos antes de arrancar (credenciales o config). ¿Corro `/m-dev-setup` para
revisar qué falta?" If confirmed, invoke `/m-dev-setup` and, once it reports everything OK, resume with
the original `$ARGUMENTS`. If the user declines, proceed anyway but expect the affected step to fail.

---

## Phase 0: Routing

Parse `$ARGUMENTS` and dispatch immediately.

### Dispatch table

| Argument | Action |
|----------|--------|
| `setup` | → `/m-dev-setup` |
| freeform idea/description, no ticket ID | → `/m-dev-create` |
| starts with `review ` + URL | → `/m-dev-review` |
| URL containing `http` or `/pull/` | Entry point B (below) — Own PR |
| `proj-XXX migration` | → `/m-dev-migration <TICKET_ID>` |
| `proj-XXX resume` | → `/m-dev-resume <TICKET_ID>` |
| `proj-XXX reflect` | → `/m-dev-reflect <TICKET_ID>` |
| `proj-XXX status` | → `/m-dev-status <TICKET_ID>` |
| `status` (no ticket ID) | → `/m-dev-status` |
| `status epic <EPIC_KEY>` | → `/m-dev-status epic <EPIC_KEY>` |
| `status sprint` | → `/m-dev-status sprint` |
| `proj-XXX` (no subcommand) | Entry point A (below) — full core loop |
| `db-sync <project>` | → `/m-dev-db-sync <project>` |
| `proj-XXX db-sync <project>` | → `/m-dev-db-sync <project>` (ticket ID for context only) |
| `db-sync config <project>` | → `/m-dev-db-sync config <project>` |

For routed sibling skills: invoke the target with the arguments and follow its instructions entirely. Do not proceed to any other phase in this file.

---

### Entry point B — Own PR (resume / review comments)

Read [references/own-pr.md](references/own-pr.md) and follow it. Do not load ticket-loop references for this route.

### Entry point A — Ticket ID (full core loop)

Read [references/ticket-intake.md](references/ticket-intake.md) and follow it. When that phase reaches branch setup, read [references/branch-development.md](references/branch-development.md). At validation, read [references/validation-delivery.md](references/validation-delivery.md). Read each reference only when its phase starts; preserve all gates and permissions in those files.

---

## Related sibling skills

Not inlined here — each is independently invokable and has its own SKILL.md:

- `/m-dev-setup` — first-run setup / credentials & environment health check (Phase -1)
- `/m-dev-create` — spec and file a brand-new ticket
- `/m-dev-assess` — technical deep dive (Phase 0.5)
- `/m-dev-pr` — create PR / handle review comments (Phases 7–8)
- `/m-dev-reflect` — snapshot / closing reflection
- `/m-dev-resume` — reconstruct context for a ticket already in progress
- `/m-dev-review` — external code review of a teammate's PR (Entry point C)
- `/m-dev-migration` — backend-api DB migration workflow
- `/m-dev-status` — read-only ticket/workspace state
- `/m-dev-db-sync` — pull a production DB snapshot

Separate command family (not a `m-dev-*` sibling, no code/ticket/PR logic): `/m-manager`, `/m-manager-create`,
`/m-manager-update` — manage `Business/<cliente>/` context. `/m-dev-assess` (Phase 0.5) delegates to
`/m-manager-create` automatically the first time it meets a repo with no client association. The relation
also runs the other way: `/m-manager`'s Phase 2 (requirement intake) delegates *into* `/m-dev` — which
routes to `/m-dev-create` — whenever a client requirement turns out to need development; `/m-manager` never
files the ticket itself.
