"""Token-saving routes keep their gates and preserve command failures."""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import context_guard
import code_slice
import context_inventory
import tool_output


class HarnessBudgetTest(unittest.TestCase):
    def test_progressive_skill_routes_keep_gates(self):
        dev = (ROOT / "skills/m-dev/SKILL.md").read_text()
        assess = (ROOT / "skills/m-dev-assess/SKILL.md").read_text()
        for name in ("own-pr", "ticket-intake", "branch-development", "validation-delivery"):
            self.assertIn(f"references/{name}.md", dev)
            self.assertTrue((ROOT / f"skills/m-dev/references/{name}.md").is_file())
        for name in ("context-exploration", "decision-persistence"):
            self.assertIn(f"references/{name}.md", assess)
            self.assertTrue((ROOT / f"skills/m-dev-assess/references/{name}.md").is_file())
        delivery = (ROOT / "skills/m-dev/references/validation-delivery.md").read_text()
        self.assertIn("Ask for explicit user authorization", delivery)
        self.assertIn("**NEVER** add `Co-Authored-By`", delivery)
        decision = (ROOT / "skills/m-dev-assess/references/decision-persistence.md").read_text()
        self.assertIn("Decision Gate", decision)
        self.assertIn("Persist Assessment", decision)

    def test_trim_preserves_diagnostics_and_exit_status(self):
        output = "start\n" + "noise\n" * 500 + "ERROR critical failure\n" + "end\n"
        trimmed = tool_output.trim(output, 500)
        self.assertLessEqual(len(trimmed), 500)
        self.assertIn("start", trimmed)
        self.assertIn("ERROR critical failure", trimmed)
        self.assertIn("end", trimmed)
        run = subprocess.run([sys.executable, str(ROOT / "scripts/tool_output.py"), "--max-chars", "500",
                              "--", sys.executable, "-c", "print('failure'); raise SystemExit(7)"],
                             capture_output=True, text=True)
        self.assertEqual(run.returncode, 7)
        self.assertIn("failure", run.stdout)

    def test_guard_requests_checkpoint_after_110k(self):
        self.assertNotIn("guardá ahora", context_guard.advice(70000))
        self.assertIn("guardá uno local", context_guard.advice(110000))

    def test_code_slice_bounds_output_and_rejects_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "code.py"
            source.write_text("".join(f"line {n}\n" for n in range(1, 101)))
            shown = code_slice.render(source, 50, 2, 500)
            self.assertIn("48: line 48", shown)
            self.assertIn("52: line 52", shown)
            self.assertNotIn("47: line 47", shown)
            secret = Path(directory) / "credentials.md"
            secret.write_text("private")
            with self.assertRaises(ValueError):
                code_slice.render(secret, 1, 1, 500)

    def test_skill_descriptions_stay_small_and_discoverable(self):
        report = context_inventory.inventory()
        self.assertLess(report["skill_description_bytes"], 4500)
        self.assertGreaterEqual(report["skill_count"], 20)
        for path in (ROOT / "skills").glob("*/SKILL.md"):
            frontmatter = path.read_text().split("---", 2)[1]
            if (path.parent / "UPSTREAM.md").is_file():
                self.assertRegex(frontmatter, r"(?m)^description:")  # terceros: su formato
            else:
                self.assertIn(f"Use /{path.parent.name}", frontmatter)


if __name__ == "__main__":
    unittest.main()
