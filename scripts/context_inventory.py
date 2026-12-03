#!/usr/bin/env python3
"""Read-only inventory of persistent Claude Code context in this workspace.

Reports sizes and names only; never prints settings values or credentials.
For live context categories and loaded MCP schemas, run /context all in Claude Code.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def read_json(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def inventory(root=ROOT, home=None):
    home = home or Path.home()
    instructions = {name: (root / name).stat().st_size for name in
                    ("AGENTS.md", "CLAUDE.md", "CLAUDE.local.md", "agent-context.md")
                    if (root / name).is_file()}
    skills = {}
    for path in (root / "skills").glob("*/SKILL.md"):
        content = path.read_text(encoding="utf-8", errors="replace")
        frontmatter = content.split("---", 2)[1] if content.startswith("---") else ""
        description = next((line for line in frontmatter.splitlines() if line.startswith("description:")), "")
        skills[path.parent.name] = len(description)
    locations = [read_json(root / ".claude/settings.json"), read_json(home / ".claude/settings.json"),
                 read_json(home / ".claude.json")]
    project = locations[-1].get("projects", {}).get(str(root), {})
    mcp = set(project.get("mcpServers", {}))
    plugins = set()
    for settings in locations:
        mcp.update(settings.get("mcpServers", {}))
        plugins.update(k for k, enabled in settings.get("enabledPlugins", {}).items() if enabled)
    return {"instruction_bytes": instructions, "skill_count": len(skills),
            "skill_description_bytes": sum(skills.values()),
            "longest_skill_descriptions": sorted(skills.items(), key=lambda item: -item[1])[:5],
            "mcp_server_names": sorted(mcp), "enabled_plugin_names": sorted(plugins)}


if __name__ == "__main__":
    print(json.dumps(inventory(), ensure_ascii=False, indent=2))
