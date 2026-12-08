"""Tests de worktree_gc (MSOF-814): solo borra worktrees viejos que no pueden perder trabajo."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import worktree_gc as gc  # noqa: E402

LATER = time.time() + 30 * 86400


def git(*args):
    subprocess.run(["git", *args], check=True, capture_output=True)


class WorktreeGcTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.repo, self.wts = os.path.join(d, "repo"), os.path.join(d, "worktrees")
        os.makedirs(self.wts)
        git("init", "-q", "-b", "main", self.repo)
        git("-C", self.repo, "config", "user.email", "t@t")
        git("-C", self.repo, "config", "user.name", "t")
        with open(os.path.join(self.repo, ".gitignore"), "w") as f:
            f.write("node_modules/\n.env\nsecret.txt\n")
        with open(os.path.join(self.repo, ".env"), "w") as f:
            f.write("A=1\n")
        git("-C", self.repo, "add", ".gitignore")
        git("-C", self.repo, "commit", "-q", "-m", "base")
        self.old_logs = gc.DELEGATIONS
        gc.DELEGATIONS = os.path.join(d, "delegations")

    def tearDown(self):
        gc.DELEGATIONS = self.old_logs
        self.tmp.cleanup()

    def add(self, name):
        path = os.path.join(self.wts, name)
        git("-C", self.repo, "worktree", "add", "-q", "-b", name, path, "main")
        return path

    def assess(self, path, **kw):
        return gc.assess(path, 7, False, set(), now=kw.pop("now", LATER), **kw)

    def test_clean_old_worktree_is_removed_with_branch(self):
        path = self.add("viejo")
        os.makedirs(os.path.join(path, "node_modules", "x"))
        with open(os.path.join(path, ".env"), "w") as f:
            f.write("A=1\n")  # copia idéntica del checkout principal
        info = self.assess(path)
        self.assertEqual(info["decision"], "remove", info)
        self.assertTrue(info["delete_branch"])
        ok, _ = gc.remove(info)
        self.assertTrue(ok)
        self.assertFalse(os.path.exists(path))
        branches = subprocess.run(["git", "-C", self.repo, "branch", "--format=%(refname:short)"],
                                  capture_output=True, text=True).stdout.split()
        self.assertEqual(branches, ["main"])

    def test_recent_worktree_is_kept(self):
        info = self.assess(self.add("nuevo"), now=time.time())
        self.assertEqual(info["decision"], "keep")
        self.assertIn("activo", info["reason"])

    def test_uncommitted_changes_are_kept(self):
        path = self.add("sucio")
        with open(os.path.join(path, "nuevo.txt"), "w") as f:
            f.write("x\n")
        info = self.assess(path)
        self.assertEqual(info["decision"], "keep")
        self.assertIn("sin commitear", info["reason"])

    def test_unknown_ignored_files_are_kept(self):
        path = self.add("ignorado")
        with open(os.path.join(path, "secret.txt"), "w") as f:
            f.write("x\n")
        with open(os.path.join(path, ".env"), "w") as f:
            f.write("A=2\n")  # distinto del principal: puede ser trabajo
        info = self.assess(path)
        self.assertEqual(info["decision"], "keep")
        self.assertIn("secret.txt", info["reason"])
        self.assertIn(".env", info["reason"])

    def test_own_commits_are_kept_without_merged_pr(self):
        path = self.add("con-commit")
        with open(os.path.join(path, "f.txt"), "w") as f:
            f.write("x\n")
        git("-C", path, "add", "f.txt")
        git("-C", path, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "propio")
        info = self.assess(path)
        self.assertEqual(info["decision"], "keep")
        self.assertIn("1 commit(s) sin integrar", info["reason"])

    def test_merged_pr_must_match_local_head(self):
        path = self.add("feature-x")
        head = subprocess.run(["git", "-C", path, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
        fake = os.path.join(self.tmp.name, "bin")
        os.makedirs(fake)
        with open(os.path.join(fake, "gh"), "w") as f:
            f.write(f"#!/bin/sh\necho '[{{\"headRefOid\": \"{head}\"}}]'\n")
        os.chmod(os.path.join(fake, "gh"), 0o755)
        old = os.environ["PATH"]
        os.environ["PATH"] = fake + os.pathsep + old
        try:
            self.assertTrue(gc.pr_merged(path, "feature-x"))
            self.assertFalse(gc.pr_merged(path, "develop"))  # rama larga: nunca por PR mergeado
            with open(os.path.join(fake, "gh"), "w") as f:
                f.write("#!/bin/sh\necho '[{\"headRefOid\": \"otro\"}]'\n")
            self.assertFalse(gc.pr_merged(path, "feature-x"))  # commits después del merge
        finally:
            os.environ["PATH"] = old

    def test_cron_reference_keeps_worktree(self):
        path = self.add("cron")
        info = self.assess(path, refs=f"0 8 * * * python3 {path}/scripts/x.py >> log 2>&1")
        self.assertEqual(info["decision"], "keep")
        self.assertIn("cron", info["reason"])
        other = self.assess(self.add("cron2"), refs=f"0 8 * * * python3 {path}/scripts/x.py")
        self.assertEqual(other["decision"], "remove", other)  # prefijo parecido no cuenta

    def test_locked_worktree_is_kept(self):
        path = self.add("lock")
        git("-C", self.repo, "worktree", "lock", path)
        self.assertIn("bloqueado", self.assess(path)["reason"])

    def test_delegation_changes_saved_in_patch_count_as_preserved(self):
        path = self.add("delegate-d-1")
        with open(os.path.join(path, "nuevo.txt"), "w") as f:
            f.write("hola\n")
        run = os.path.join(gc.DELEGATIONS, "d-1")
        os.makedirs(run)
        with open(os.path.join(run, "meta.json"), "w") as f:
            json.dump({"id": "d-1"}, f)
        with open(os.path.join(run, "diff.patch"), "w") as f:
            f.write("\n=== archivo nuevo: nuevo.txt\nhola\n")
        self.assertEqual(self.assess(path)["decision"], "remove")
        with open(os.path.join(path, "nuevo.txt"), "a") as f:
            f.write("cambio posterior\n")
        self.assertEqual(self.assess(path)["decision"], "keep")

    def test_main_checkout_and_plain_dirs_are_never_candidates(self):
        self.assertIn("checkout principal", self.assess(self.repo)["reason"])
        plain = os.path.join(self.wts, "suelto")
        os.makedirs(plain)
        self.assertIn("no es un worktree", self.assess(plain)["reason"])

    def test_cli_dry_run_does_not_delete(self):
        path = self.add("dry")
        os.utime(path)
        rc = gc.main(["--root", self.wts, "--days", "-1", "--no-gh", "--no-size"])
        self.assertEqual(rc, 0)
        self.assertTrue(os.path.isdir(path))


if __name__ == "__main__":
    unittest.main()
