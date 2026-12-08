"""Integration checks for delegation lifecycle and shared memory writers."""
import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "scripts"))
import delegate
import memory_compile
import memory_store
import correction_miner


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


class DelegationLifecycleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.email", "test@example.invalid")
        git(self.repo, "config", "user.name", "Test")
        (self.repo / "app.txt").write_text("before\n")
        git(self.repo, "add", "app.txt")
        git(self.repo, "commit", "-qm", "initial")
        self.logs = self.root / "logs"
        self.worktrees = self.root / "worktrees"
        self.worktrees.mkdir()
        self.patches = [mock.patch.object(delegate, "LOGS", str(self.logs)),
                        mock.patch.object(delegate, "WORKTREES", str(self.worktrees))]
        for patch in self.patches:
            patch.start()
            self.addCleanup(patch.stop)

    def run_delegate(self, mode="write", edit=None):
        brief = self.root / "brief.md"
        brief.write_text("Objetivo: cambiar app.txt\n")
        args = SimpleNamespace(repo=str(self.repo), dir=None, base="HEAD", brief=str(brief),
                               context=None, agent="codex", mode=mode, timeout=30, model=None,
                               effort=None, title=None, ticket=None, route_id=None, task_kind="implementation",
                               claude_baseline_tokens=1000, allow_shared=False)

        def fake_agent(meta, prompt, resume=None):
            if edit:
                edit(Path(meta["dir"]))
            return ({"status": "done", "summary": "hecho", "files_changed": [],
                     "validation": {"command": "", "passed": None, "output_tail": ""},
                     "open_questions": []}, None)

        before = set(p.name for p in self.logs.iterdir()) if self.logs.exists() else set()
        with mock.patch.object(delegate, "exec_agent", side_effect=fake_agent), contextlib.redirect_stdout(io.StringIO()):
            delegate.cmd_run(args)
        return (set(p.name for p in self.logs.iterdir()) - before).pop()  # la delegación recién creada

    def test_read_mode_detects_changed_untracked_content(self):
        (self.repo / "notes.txt").write_text("before")
        before = delegate.git_state(str(self.repo))
        (self.repo / "notes.txt").write_text("after")
        self.assertNotEqual(before, delegate.git_state(str(self.repo)))

    def test_existing_directory_must_be_git_for_read_mode(self):
        plain = self.root / "plain"
        plain.mkdir()
        brief = self.root / "brief.md"
        brief.write_text("Objetivo: investigar\n")
        args = SimpleNamespace(repo=None, dir=str(plain), base="HEAD", brief=str(brief),
                               context=None, agent="codex", mode="read", timeout=30, model=None,
                               effort=None, title=None, ticket=None, route_id=None, task_kind="investigation",
                               claude_baseline_tokens=None, allow_shared=False)
        with self.assertRaises(SystemExit):
            delegate.cmd_run(args)

    def test_read_violation_is_error(self):
        def edit(wt):
            (wt / "notes.txt").write_text("unexpected")
        rid = self.run_delegate(mode="read", edit=edit)
        meta = delegate.load_meta(rid)
        self.assertEqual(meta["status"], "error")
        self.assertTrue(meta["read_violation"])
        self.assertEqual(git(meta["dir"], "ls-files", "--stage", "notes.txt").stdout, "")

    def test_cleanup_requires_review_and_verified_integration(self):
        rid = self.run_delegate(edit=lambda wt: (wt / "app.txt").write_text("after\n"))
        cleanup = SimpleNamespace(id=rid, discard=False, reason=None)
        with self.assertRaises(SystemExit):
            delegate.cmd_cleanup(cleanup)
        review = SimpleNamespace(id=rid, verdict="accepted", note="OK", integrated_in=None,
                                 review_minutes=2.0, claude_review_tokens=200, keep_worktree=True)
        with self.assertRaises(SystemExit):
            delegate.cmd_review(review)
        patch = self.logs / rid / "diff.patch"
        git(self.repo, "apply", str(patch))
        review.integrated_in = str(self.repo)
        with contextlib.redirect_stdout(io.StringIO()):
            delegate.cmd_review(review)
            delegate.cmd_cleanup(cleanup)
        self.assertFalse(Path(delegate.load_meta(rid)["worktree"]["path"]).exists())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            delegate.cmd_stats(SimpleNamespace())
        self.assertIn("implementation 1/1 aceptadas", out.getvalue())
        self.assertIn("revisión: 2.0 min", out.getvalue())
        self.assertIn("baseline Claude declarada: 1k tokens", out.getvalue())
        self.assertIn("+800 tokens estimados", out.getvalue())

    def test_cleanup_refuses_changes_after_review(self):
        rid = self.run_delegate(edit=lambda wt: (wt / "app.txt").write_text("after\n"))
        git(self.repo, "apply", str(self.logs / rid / "diff.patch"))
        review = SimpleNamespace(id=rid, verdict="accepted", note="OK", integrated_in=str(self.repo),
                                 review_minutes=None, claude_review_tokens=None, keep_worktree=True)
        with contextlib.redirect_stdout(io.StringIO()):
            delegate.cmd_review(review)
        wt = Path(delegate.load_meta(rid)["dir"])
        (wt / "app.txt").write_text("changed later\n")
        with self.assertRaises(SystemExit):
            delegate.cmd_cleanup(SimpleNamespace(id=rid, discard=False, reason=None))
        self.assertTrue(wt.exists())

    def test_rejected_work_requires_explicit_discard(self):
        rid = self.run_delegate(edit=lambda wt: (wt / "app.txt").write_text("rejected\n"))
        review = SimpleNamespace(id=rid, verdict="rejected", note="incorrecto", integrated_in=None,
                                 review_minutes=None, claude_review_tokens=None)
        with contextlib.redirect_stdout(io.StringIO()):
            delegate.cmd_review(review)
        with self.assertRaises(SystemExit):
            delegate.cmd_cleanup(SimpleNamespace(id=rid, discard=False, reason=None))
        with contextlib.redirect_stdout(io.StringIO()):
            delegate.cmd_cleanup(SimpleNamespace(id=rid, discard=True, reason="patch rechazado"))
        self.assertFalse(Path(delegate.load_meta(rid)["worktree"]["path"]).exists())

    def test_review_removes_worktree_when_integrated_or_discarded(self):
        # MSOF-814: los worktrees se acumulaban porque cleanup era un paso manual aparte.
        rid = self.run_delegate(edit=lambda wt: (wt / "app.txt").write_text("after\n"))
        git(self.repo, "apply", str(self.logs / rid / "diff.patch"))
        wt = Path(delegate.load_meta(rid)["dir"])
        (wt / "node_modules").mkdir()  # ignorado regenerable: no frena el borrado
        git_dir = Path(git(self.repo, "rev-parse", "--absolute-git-dir").stdout.strip())
        (git_dir / "info" / "exclude").write_text("node_modules/\n")
        (wt / "node_modules" / "x.js").write_text("x")
        with contextlib.redirect_stdout(io.StringIO()):
            delegate.cmd_review(SimpleNamespace(id=rid, verdict="accepted", note="OK", integrated_in=str(self.repo),
                                                review_minutes=None, claude_review_tokens=None))
        self.assertFalse(wt.exists())
        rejected = self.run_delegate(edit=lambda wt: (wt / "app.txt").write_text("rejected\n"))
        wt = Path(delegate.load_meta(rejected)["dir"])
        review = SimpleNamespace(id=rejected, verdict="rejected", note="incorrecto", integrated_in=None,
                                 review_minutes=None, claude_review_tokens=None, discard=False)
        with contextlib.redirect_stdout(io.StringIO()):
            delegate.cmd_review(review)
        self.assertTrue(wt.exists())  # sin --discard, un rechazo no se borra solo
        review.discard = True
        with contextlib.redirect_stdout(io.StringIO()):
            delegate.cmd_review(review)
        self.assertFalse(wt.exists())

    def test_cleanup_refuses_ignored_files(self):
        rid = self.run_delegate(edit=lambda wt: (wt / "app.txt").write_text("after\n"))
        git(self.repo, "apply", str(self.logs / rid / "diff.patch"))
        review = SimpleNamespace(id=rid, verdict="accepted", note="OK", integrated_in=str(self.repo),
                                 review_minutes=None, claude_review_tokens=None, keep_worktree=True)
        with contextlib.redirect_stdout(io.StringIO()):
            delegate.cmd_review(review)
        wt = Path(delegate.load_meta(rid)["dir"])
        git_dir = Path(git(self.repo, "rev-parse", "--absolute-git-dir").stdout.strip())
        (git_dir / "info" / "exclude").write_text("cache/\n")
        (wt / "cache").mkdir()
        (wt / "cache" / "artifact.txt").write_text("keep me")
        with self.assertRaises(SystemExit):
            delegate.cmd_cleanup(SimpleNamespace(id=rid, discard=False, reason=None))
        self.assertTrue((wt / "cache" / "artifact.txt").exists())


class MemoryWriterTest(unittest.TestCase):
    def test_legacy_codex_output_does_not_count_reasoning_twice(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.object(delegate, "LOGS", d):
            run = Path(d) / "old"
            run.mkdir()
            (run / "events-1.jsonl").write_text(json.dumps({"type": "turn.completed", "usage": {
                "output_tokens": 100, "reasoning_output_tokens": 40}}) + "\n")
            meta = {"id": "old", "agent": "codex", "usage": {"output": 140}}
            self.assertEqual(delegate.output_tokens(meta), 100)
            self.assertEqual(delegate.output_tokens(dict(meta, usage_schema=2)), 140)

    def test_compiled_digest_uses_unique_temps(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "repo-test.md")
            with ThreadPoolExecutor(max_workers=8) as pool:
                list(pool.map(lambda i: memory_compile.write_if_changed(path, str(i)), range(30)))
            self.assertTrue(os.path.isfile(path))
            self.assertFalse(list(Path(d).glob(".compile-*")))

    def test_concurrent_correction_runs_preserve_both_transcripts(self):
        with tempfile.TemporaryDirectory() as d:
            mem = Path(d) / "memory"
            cor = mem / "corrections"
            cor.mkdir(parents=True)
            (mem / "global_rules.json").write_text('{"rules": []}')
            paths = []
            for i in range(2):
                path = Path(d) / f"session-{i}.jsonl"
                events = [
                    {"type": "assistant", "message": {"content": [{"type": "text", "text": "Terminé."}]}},
                    {"type": "user", "message": {"content": f"No, corregí el caso {i}."}},
                ]
                path.write_text("\n".join(json.dumps(e) for e in events) + "\n")
                paths.append(str(path))
            patches = [mock.patch.object(memory_store, "MEM", str(mem)),
                       mock.patch.object(memory_store, "LOCK", str(mem / ".lock")),
                       mock.patch.object(correction_miner, "MEM", str(mem)),
                       mock.patch.object(correction_miner, "COR", str(cor)),
                       mock.patch.object(correction_miner, "STATE", str(cor / ".state.json")),
                       mock.patch.object(correction_miner, "INBOX", str(cor / "inbox.jsonl")),
                       mock.patch.object(correction_miner, "STATS", str(mem / "evidence" / "rule_stats.json"))]
            with contextlib.ExitStack() as stack:
                for patch in patches:
                    stack.enter_context(patch)
                with contextlib.redirect_stdout(io.StringIO()), ThreadPoolExecutor(max_workers=2) as pool:
                    list(pool.map(lambda path: correction_miner.run(0, False, only=path), paths))
                inbox = [json.loads(line) for line in (cor / "inbox.jsonl").read_text().splitlines()]
                state = json.loads((cor / ".state.json").read_text())
                self.assertEqual(len(inbox), 2)
                self.assertEqual(set(state), set(paths))
                (cor / ".state.json").write_text("{broken")
                with self.assertRaises(memory_store.MemoryCorrupt):
                    correction_miner.run(0, False, only=paths[0])
                self.assertEqual((cor / ".state.json").read_text(), "{broken")


if __name__ == "__main__":
    unittest.main()
