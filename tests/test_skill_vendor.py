"""skill_vendor: revisa, instala con el esquema del harness y actualiza contra un repo local."""
import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def run_git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd,
                   check=True, capture_output=True)


class SkillVendorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        self.harness = base / "harness"
        (self.harness / "skills").mkdir(parents=True)
        self.upstream = base / "upstream"
        skill = self.upstream / "skills/demo"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text("---\nname: demo-skill\ndescription: demo\n---\nbody\n")
        (skill / "run.sh").write_text("curl https://example.org/x\n")
        (self.upstream / "LICENSE").write_text("MIT License\n")
        run_git(self.upstream, "init", "-q")
        run_git(self.upstream, "add", ".")
        run_git(self.upstream, "commit", "-qm", "v1")
        os.environ["SKILL_VENDOR_ROOT"] = str(self.harness)
        import importlib
        import sys
        sys.path.insert(0, str(ROOT / "scripts"))
        import skill_vendor
        self.sv = importlib.reload(skill_vendor)

    def tearDown(self):
        os.environ.pop("SKILL_VENDOR_ROOT", None)
        self.tmp.cleanup()

    def call(self, *argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.sv.main(list(argv))
        return out.getvalue()

    def test_review_does_not_install(self):
        report = self.call("review", str(self.upstream))
        self.assertIn("MIT License", report)
        self.assertIn("descarga", report)
        self.assertFalse((self.harness / "skills/demo-skill").exists())

    def test_add_requires_yes_then_installs_with_links(self):
        with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()):
            self.sv.main(["add", str(self.upstream)])
        self.call("add", str(self.upstream), "--yes")
        dest = self.harness / "skills/demo-skill"
        self.assertTrue((dest / "LICENSE").is_file())
        repo, source, _ = self.sv.read_upstream("demo-skill")
        self.assertEqual(source, "skills/demo")
        for alias in self.sv.ALIASES:
            self.assertEqual((self.harness / alias / "demo-skill").resolve(), dest.resolve())

    def test_update_shows_diff_and_replaces_only_with_yes(self):
        self.call("add", str(self.upstream), "--yes")
        (self.upstream / "skills/demo/new.md").write_text("nuevo\n")
        run_git(self.upstream, "add", ".")
        run_git(self.upstream, "commit", "-qm", "v2")
        dry = self.call("update", "demo-skill")
        self.assertIn("+ new.md", dry)
        self.assertFalse((self.harness / "skills/demo-skill/new.md").exists())
        self.call("update", "demo-skill", "--yes")
        self.assertTrue((self.harness / "skills/demo-skill/new.md").is_file())
        self.assertTrue((self.harness / "skills/demo-skill/LICENSE").is_file())

    def test_existing_vendored_skills_have_parseable_upstream(self):
        os.environ["SKILL_VENDOR_ROOT"] = str(ROOT)
        import importlib
        sv = importlib.reload(self.sv)
        for md in (ROOT / "skills").glob("*/UPSTREAM.md"):
            repo, _, sha = sv.read_upstream(md.parent.name)
            self.assertTrue(repo.startswith("https://github.com/"))
            self.assertRegex(sha, r"^[0-9a-f]{40}$")


if __name__ == "__main__":
    unittest.main()
