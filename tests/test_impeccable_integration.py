"""The shared Impeccable install stays discoverable without duplicating its files."""
import json
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class ImpeccableIntegrationTest(unittest.TestCase):
    def test_shared_skill_and_licenses(self):
        skill = ROOT / "skills/impeccable"
        self.assertIn("name: impeccable", (skill / "SKILL.md").read_text())
        self.assertTrue((skill / "LICENSE").is_file())
        self.assertTrue((skill / "NOTICE.md").is_file())
        for alias in (".claude/skills", ".agent/skills", ".agents/skills", ".codex/skills"):
            link = ROOT / alias / "impeccable"
            self.assertTrue(link.is_symlink())
            self.assertEqual(link.resolve(), skill.resolve())
        self.assertEqual(len(list((ROOT / ".claude/agents").glob("impeccable-*.md"))), 5)

    def test_detector_hooks_preserve_existing_harness_hooks(self):
        claude = json.loads((ROOT / ".claude/settings.json").read_text())
        codex = json.loads((ROOT / ".codex/hooks.json").read_text())
        self.assertEqual(claude["env"]["IMPECCABLE_HOOK_QUIET"], "1")
        self.assertIn("scripts/session_context.py", str(claude["hooks"]["SessionStart"]))
        self.assertIn("skills/impeccable/scripts/impeccable", str(claude["hooks"]["Stop"]))
        self.assertIn("impeccable", str(codex["hooks"]["PostToolUse"]))
        self.assertIn("impeccable", str(codex["hooks"]["Stop"]))

    def test_taste_skill_shared_install(self):
        skill = ROOT / "skills/design-taste-frontend"
        self.assertIn("name: design-taste-frontend", (skill / "SKILL.md").read_text())
        self.assertTrue((skill / "LICENSE").is_file())
        self.assertTrue((skill / "UPSTREAM.md").is_file())
        for alias in (".claude/skills", ".agent/skills", ".agents/skills", ".codex/skills"):
            link = ROOT / alias / "design-taste-frontend"
            self.assertTrue(link.is_symlink())
            self.assertEqual(link.resolve(), skill.resolve())

    def test_vendored_skills_are_linked_for_every_agent(self):
        for upstream in (ROOT / "skills").glob("*/UPSTREAM.md"):
            skill = upstream.parent
            self.assertIn(f"name: {skill.name}", (skill / "SKILL.md").read_text())
            self.assertTrue(any(skill.glob("LICEN[CS]E*")), skill.name)
            for alias in (".claude/skills", ".agent/skills", ".agents/skills", ".codex/skills"):
                link = ROOT / alias / skill.name
                self.assertTrue(link.is_symlink(), f"{alias}/{skill.name}")
                self.assertEqual(link.resolve(), skill.resolve())


if __name__ == "__main__":
    unittest.main()
