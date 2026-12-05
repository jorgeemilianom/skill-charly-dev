---
name: m-dev-setup
description: "Use /m-dev-setup to check or initialize local config, backoffice tracker access, GitHub auth, tools, and cloned repos."
allowed-tools: Bash Read Write
---

# Dev Setup — First-Run Setup & Health Check

Run for: **$ARGUMENTS**

`$ARGUMENTS` is empty (full interactive setup) or `check` (read-only verification only, no prompts —
used by `/m-dev`'s precondition check).

---

## Step 0 — Locate workspace root

```bash
WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
[ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
```

---

## Step 1 — config.sh

```bash
[ -f "$WS/config.sh" ] && echo EXISTS || echo MISSING
```

**If `MISSING`:**
- In `check` mode: report missing, stop here (don't scaffold interactively during a check).
- Otherwise: `cp "$WS/config.example.sh" "$WS/config.sh"`, then ask the user for each value one at a
  time (none of these are secrets — safe to ask and write directly):
  - `PROJECT_KEY` (project key in the backoffice tracker, uppercase, e.g. `PROJ`)
  - `PROJECT_KEY_LOWER` (same, lowercase, used in branch names)
  - `PROJECTS_MCP_URL` / `PROJECTS_WEB_URL` (backoffice MCP endpoint and web base, e.g. `https://your-backoffice/api/index.php/mcp`)
  - `REPOS` (space-separated repo directory names, implementation order — backend first)
  - `PROJECTS_SUBDIR` (subfolder repos live under, e.g. `projects` — empty for flat layout)
  - `SPECIAL_REPO_PATTERNS` / `SPECIAL_REPO_BASE` (repos with a non-`master` base branch, if any)
  - `DB_SYNC_REPOS` (repos supporting `/m-dev-db-sync` — empty to disable)
  Write each answer into `$WS/config.sh` (replace the corresponding `export VAR="..."` line). Leave
  `PROJECTS_MCP_KEY_FILE` and `CLAUDE_MEMORY_INDEX` as their defaults unless the user has a reason to override.

**If `EXISTS`:**
```bash
source "$WS/scripts/workspace-env.sh"
echo "PROJECT_KEY=$PROJECT_KEY REPOS=$REPOS PROJECTS_SUBDIR=$PROJECTS_SUBDIR"
```
Show current values. In interactive mode (not `check`), ask if the user wants to change anything;
otherwise continue.

---

## Step 2 — Required tools

```bash
command -v gh >/dev/null && echo "gh: OK" || echo "gh: MISSING — https://cli.github.com/"
command -v uv >/dev/null && echo "uv: OK" || echo "uv: MISSING — https://github.com/astral-sh/uv"
```

If either is missing, show the install link and stop — nothing else works without them.

---

## Step 3 — Backoffice tracker access

```bash
python3 "$WS/scripts/projects.py" check
```

`OK · <url> · proyecto <KEY> · estados: ...` means URL, API key and project all work.

**If it fails for the key** (missing or `Invalid or expired API Key`): never ask for the key in chat.
Tell the user:

> "Falta la API key MCP del backoffice. Generala en el backoffice (Admin → MCP, business dueño del
> proyecto) y guardala vos mismo en una terminal: `echo 'PROJECTS_MCP_KEY=<key>' > ~/.env.projects && chmod 600 ~/.env.projects`.
> Después volvé a correr `/m-dev-setup`."

If it fails for the project (`Proyecto no encontrado`), fix `PROJECT_KEY` in `config.sh`. Stop here in
both modes while it fails — nothing ticket-related works without this.

---

## Step 4 — GitHub CLI auth

```bash
gh auth status &>/dev/null && echo "gh auth: OK" || echo "gh auth: MISSING"
```

**If `MISSING`**: tell the user to run `gh auth login` themselves (same reasoning as the API key — it's an
interactive/browser flow this agent can't drive), then re-run `/m-dev-setup` to confirm.

---

## Step 5 — Folder scaffold

Skip this step in `check` mode (read-only).

```bash
mkdir -p "$WS/projects" "$WS/scripts/local" "$WS/memory/tickets" "$WS/memory/assessments" "$WS/memory/snapshots"
MANIFEST="$WS/scripts/local/MANIFEST.json"
[ -f "$MANIFEST" ] || printf '{\n  "scripts": []\n}\n' > "$MANIFEST"
```

---

## Step 6 — Repos check

```bash
source "$WS/scripts/workspace-env.sh"
for REPO in $REPOS; do
  if [ -d "$WS/${PROJECTS_PREFIX}$REPO/.git" ]; then
    echo "$REPO: present"
  else
    echo "$REPO: MISSING — git clone it into $WS/${PROJECTS_PREFIX}$REPO"
  fi
done
```

For each missing repo, remind the user to `git clone <url> "$WS/${PROJECTS_PREFIX}<repo>"` themselves —
this skill has no way to know their private repo URLs.

---

## Step 7 — Summary

Print a short checklist, one line per check from Steps 1–6, ✅ or ❌. If everything is ✅:

> "Todo listo. Corré `/m-dev <TICKET_ID>` para arrancar, o `/m-dev-create \"<idea>\"` si todavía no hay
> ticket."

If anything is ❌, list the exact remaining commands the user needs to run themselves (API key file, `gh
auth login`, missing `git clone`s) — don't repeat generic advice, be specific to what's actually
missing.
