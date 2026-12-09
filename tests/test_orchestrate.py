"""Tests del orquestador: validación del plan, reparto Codex/Claude y corrida end-to-end con agentes falsos."""
import json
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import orchestrate as orch  # noqa: E402

FAKE_AGENT = textwrap.dedent(r'''
    #!/usr/bin/env python3
    """Agente falso: escribe un archivo dentro del alcance pedido y responde con el schema del harness."""
    import json, os, re, sys
    agent = os.path.basename(sys.argv[0])
    args = sys.argv[1:]
    if agent == "codex":
        prompt, cwd = args[-1], args[args.index("-C") + 1]
        out = args[args.index("-o") + 1]
    else:
        prompt, cwd, out = args[args.index("-p") + 1], os.getcwd(), None
    if f"FAIL_{agent.upper()}" in prompt:
        sys.exit(3)
    model = args[args.index("-m") + 1] if "-m" in args else (args[args.index("--model") + 1] if "--model" in args else "")
    cheap = model in ("gpt-6-luna", "haiku")
    files = []
    m = re.search(r"Alcance \(solo podés modificar/crear archivos dentro de\): (\S+)", prompt)
    if m:
        target = m.group(1).rstrip(",")
        path = os.path.join(cwd, target, f"{agent}.txt") if target.endswith("/") else os.path.join(cwd, target)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        open(path, "w").write(f"hecho por {agent}\n")
        files.append(os.path.relpath(path, cwd))
    if "OUTSIDE" in prompt:
        open(os.path.join(cwd, "fuera.txt"), "w").write("x\n")
    weak = "WEAK_CHEAP" in prompt and cheap
    result = {"status": "done", "summary": f"ok {agent} {model}", "files_changed": files,
              "validation": {"command": "t", "passed": False if weak else None, "output_tail": ""},
              "open_questions": [], "findings": []}
    if agent == "codex":
        print(json.dumps({"type": "thread.started", "thread_id": "t1"}))
        print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}}))
        json.dump(result, open(out, "w"))
    else:
        print(json.dumps({"session_id": "s1", "usage": {"input_tokens": 10, "output_tokens": 5},
                          "structured_output": result}))
''').lstrip()


def task(tid, **kw):
    t = {"id": tid, "brief": f"Objetivo: {tid}", "scope": [f"{tid}/"], "estimated_minutes": 10}
    t.update(kw)
    return t


class ValidateTest(unittest.TestCase):
    def plan(self, tasks, **kw):
        p = {"repo": ROOT, "tasks": tasks}
        p.update(kw)
        return p

    def test_balances_auto_tasks_between_agents(self):
        p = self.plan([task("a"), task("b"), task("c", estimated_minutes=20)])
        load, _ = orch.validate(p, history=[])
        self.assertEqual(load, {"codex": 20, "claude": 20})
        self.assertEqual({t["agent"] for t in p["tasks"]}, {"codex", "claude"})

    def test_rejects_long_task(self):
        with self.assertRaisesRegex(orch.PlanError, "dividirla"):
            orch.validate(self.plan([task("a", estimated_minutes=45)]), history=[])

    def test_rejects_overlapping_parallel_scopes(self):
        p = self.plan([task("a", scope=["src/"]), task("b", scope=["src/api/x.ts"])])
        with self.assertRaisesRegex(orch.PlanError, "solapados"):
            orch.validate(p, history=[])

    def test_overlap_allowed_when_ordered_by_deps(self):
        p = self.plan([task("a", scope=["src/"]), task("b", scope=["src/api/"], deps=["a"])])
        orch.validate(p, history=[])

    def test_rejects_all_work_on_one_agent(self):
        p = self.plan([task("a", agent="codex"), task("b", agent="codex")])
        with self.assertRaisesRegex(orch.PlanError, "todo el trabajo"):
            orch.validate(p, history=[])
        p = self.plan([task("a", agent="codex"), task("b", agent="codex")], balance=False,
                      balance_reason="Claude sin cuota")
        orch.validate(p, history=[])

    def test_rejects_cycles_and_missing_scope(self):
        with self.assertRaisesRegex(orch.PlanError, "ciclo"):
            orch.validate(self.plan([task("a", deps=["b"]), task("b", deps=["a"])]), history=[])
        with self.assertRaisesRegex(orch.PlanError, "scope"):
            orch.validate(self.plan([task("a", scope=[])]), history=[])

    def test_history_penalty_moves_work_away_from_bad_agent(self):
        hist = [{"agent": "codex", "kind": "tests", "verdict": "rejected"}] * 4
        p = self.plan([task("a", kind="tests"), task("b", kind="implementation", estimated_minutes=5)])
        orch.validate(p, history=hist)
        self.assertEqual(next(t for t in p["tasks"] if t["id"] == "a")["agent"], "claude")

    def test_assigns_cheapest_sufficient_tier(self):
        p = self.plan([task("mec", kind="mechanical"), task("inv", kind="investigation", mode="read", scope=[]),
                       task("imp", kind="implementation", estimated_minutes=25),
                       task("chica", kind="tests", estimated_minutes=5),
                       task("fija", model="opus")], validation="make test")
        orch.validate(p, history=[])
        tiers = {t["id"]: t["tier"] for t in p["tasks"]}
        self.assertEqual(tiers, {"mec": "light", "inv": "light", "imp": "heavy", "chica": "light", "fija": None})

    def test_in_scope(self):
        self.assertTrue(orch.in_scope("src/a/b.ts", ["src/a/"]))
        self.assertTrue(orch.in_scope("src/a", ["src/a"]))
        self.assertFalse(orch.in_scope("src/ab.ts", ["src/a"]))
        self.assertTrue(orch.in_scope("x/y.py", ["x/*.py"]))


class EndToEndTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = self.tmp.name
        self.bin = os.path.join(d, "bin")
        os.makedirs(self.bin)
        for name in ("codex", "claude"):
            p = os.path.join(self.bin, name)
            with open(p, "w") as f:
                f.write(FAKE_AGENT)
            os.chmod(p, 0o755)
        self.repo = os.path.join(d, "repo")
        os.makedirs(self.repo)
        git = lambda *a: subprocess.run(["git", "-C", self.repo, *a], check=True, capture_output=True)  # noqa: E731
        git("init", "-q", "-b", "main")
        git("config", "user.email", "t@example.com")
        git("config", "user.name", "Test")
        with open(os.path.join(self.repo, "README"), "w") as f:
            f.write("base\n")
        git("add", ".")
        git("commit", "-q", "-m", "base")
        self.env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"],
                        DELEGATE_LOGS_DIR=os.path.join(d, "delegations"),
                        DELEGATE_WORKTREES_DIR=os.path.join(d, "worktrees"),
                        ORCH_LOGS_DIR=os.path.join(d, "orch"), ORCH_LAUNCH_GAP_S="0")

    def tearDown(self):
        self.tmp.cleanup()

    def run_plan(self, tasks, **kw):
        plan = {"title": "prueba", "repo": self.repo, "base": "main", "tasks": tasks}
        plan.update(kw)
        path = os.path.join(self.tmp.name, "plan.json")
        with open(path, "w") as f:
            json.dump(plan, f)
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "orchestrate.py"), "run", path],
                           env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        oid = next(line for line in r.stdout.splitlines() if line.startswith("[o-"))[1:].split("]")[0]
        with open(os.path.join(self.tmp.name, "orch", oid, "state.json")) as f:
            return json.load(f), r.stdout

    def test_parallel_split_failover_and_integration(self):
        st, out = self.run_plan([
            task("a", brief="Objetivo: a FAIL_CODEX"), task("b"),
            task("c", deps=["a", "b"]),
            task("r", mode="read", kind="investigation", scope=[], deps=["c"]),
        ], validation="test -f a/codex.txt -o -f a/claude.txt", cross_review=True)
        tasks = {t["id"]: t for t in st["plan"]["tasks"]}
        self.assertEqual(st["status"], "done", out)
        self.assertEqual({t["status"] for t in tasks.values()}, {"integrated", "done"}, out)
        self.assertEqual(tasks["a"]["agent"], "claude")  # si Codex falla, reintenta con Claude
        self.assertEqual(len(tasks["a"]["attempts"]), 2)
        agents = {t["agent"] for t in tasks.values()}
        self.assertEqual(agents, {"codex", "claude"})
        files = subprocess.run(["git", "-C", st["integration"], "ls-files"], capture_output=True,
                               text=True).stdout.split()
        for tid in "abc":
            self.assertTrue(any(f.startswith(f"{tid}/") for f in files), files)
        self.assertTrue(st["validation"]["passed"])
        self.assertIn("cross_review", st)

    def test_review_removes_worktrees_once_integrated(self):
        st, out = self.run_plan([task("a"), task("b")])
        self.assertEqual(st["status"], "done", out)
        wts = os.path.join(self.tmp.name, "worktrees")
        self.assertTrue(any(n.startswith("delegate-") for n in os.listdir(wts)))
        subprocess.run(["git", "-C", self.repo, "merge", "-q", "--ff-only", st["branch"]], check=True)
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "orchestrate.py"), "review", st["id"],
                            "--integrated-in", self.repo], env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(os.listdir(wts), [], r.stdout)  # subtareas y orch-<id> borrados (MSOF-814)
        branches = subprocess.run(["git", "-C", self.repo, "branch", "--format=%(refname:short)"],
                                  capture_output=True, text=True).stdout.split()
        self.assertEqual(branches, ["main"], r.stdout)

    def test_review_keeps_integration_not_applied(self):
        st, out = self.run_plan([task("a")])
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts", "orchestrate.py"), "review", st["id"],
                            "--integrated-in", self.repo, "--verdict", "rejected", "--note", "no sirve"],
                           env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("integración conservada", r.stdout)
        self.assertTrue(os.path.isdir(st["integration"]))
        self.assertFalse(any(n.startswith("delegate-") for n in os.listdir(os.path.join(self.tmp.name, "worktrees"))),
                         r.stdout)  # la subtarea rechazada se descarta igual

    def test_cheap_tier_escalates_once_when_validation_fails(self):
        st, out = self.run_plan([task("a", brief="Objetivo: a WEAK_CHEAP", kind="mechanical"),
                                 task("b", kind="mechanical")])
        a = next(t for t in st["plan"]["tasks"] if t["id"] == "a")
        self.assertEqual(a["status"], "integrated", out)
        self.assertEqual([x["tier"] for x in a["attempts"]], ["light", "standard"])
        self.assertIn("standard", out)

    def test_out_of_scope_blocks_dependents(self):
        st, out = self.run_plan([task("a", brief="Objetivo: a OUTSIDE"), task("b"),
                                 task("c", deps=["a"])])
        tasks = {t["id"]: t for t in st["plan"]["tasks"]}
        self.assertEqual(tasks["a"]["status"], "needs_review", out)
        self.assertIn("fuera de su alcance", tasks["a"]["reason"])
        self.assertEqual(tasks["b"]["status"], "integrated")
        self.assertEqual(tasks["c"]["status"], "blocked")
        self.assertEqual(st["status"], "needs_review")


if __name__ == "__main__":
    unittest.main()
