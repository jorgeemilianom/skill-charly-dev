# tasteskill upstream

- Repository: https://github.com/Leonxlnx/taste-skill
- Source: `skills/taste-skill` at commit `f6b76575f949707b4e3c37cd86cb44b0b98643e8` (2026-11-07)
- Install name: `design-taste-frontend`
- Version: `2.5.1`
- License: MIT (see `LICENSE`)

Single copy shared by Claude Code and Codex. `.claude/skills/design-taste-frontend`,
`.agent/skills/…`, `.agents/skills/…` and `.codex/skills/…` are symlinks to this directory
(the skill's own Stop hook looks for `gate.mjs` under `$CLAUDE_PROJECT_DIR/.claude/skills/design-taste-frontend/`).
To update, review an upstream release and replace this directory keeping the symlinks.
Requires Node 22+ and Chrome/Edge/Chromium for its browser scripts (`CHROME_PATH`); ffmpeg optional.
