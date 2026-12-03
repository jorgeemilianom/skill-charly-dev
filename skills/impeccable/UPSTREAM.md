# Impeccable upstream

- Repository: https://github.com/pbakaus/impeccable
- Source: `.agent/skills/impeccable` at commit `b49177d32788f2dc585c42831d845dacf1ebed2c`
- Claude subagents: `.claude/agents/impeccable-*.md` from the same commit
- Version: `4.10.0`
- License: Apache-2.0 (see `LICENSE` and `NOTICE.md`)

This is the single copy shared by Claude Code and Codex in this workspace. The
`.claude/skills/impeccable`, `.agent/skills/impeccable`, `.agents/skills/impeccable`,
and `.codex/skills/impeccable` paths are symlinks to this directory. To update,
review an upstream release and replace this directory while preserving these
symlinks and the workspace hook configuration.
