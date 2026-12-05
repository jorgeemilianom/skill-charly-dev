# Own PR: review comments

### Entry point B — Own PR (resume / review comments)

Use when the argument is a GitHub PR URL you authored.

```bash
gh pr view "$ARGUMENTS" --json title,body,headRefName,baseRefName,state,url,reviews,comments,reviewRequests
```

1. Extract ticket ID from the branch name (e.g. `feature/proj-42` → `PROJ-42`).
2. Read the ticket:
   ```bash
   WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
   while [ "$WS" != "/" ] && { [ ! -f "$WS/CLAUDE.md" ] || [ ! -f "$WS/config.example.sh" ]; }; do WS="$(dirname "$WS")"; done
   [ -f "$WS/CLAUDE.md" ] || WS="$(git rev-parse --show-toplevel 2>/dev/null || pwd)"
   source "$WS/scripts/workspace-env.sh"
   python3 "$PROJECTS_CLI" get "<TICKET_ID>"
   ```
3. Rename session: `/rename PROJ-XXX | <ticket summary>`
4. Check out the branch: `git fetch origin && git checkout <branch>`
5. Show state: `git log master..HEAD --oneline && git status`
6. Invoke `/m-dev-pr <TICKET_ID> review` with the detected review comments.

---

