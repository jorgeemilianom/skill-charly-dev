"""Routing, task-aware memory and historical evaluation without live agents."""
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "scripts"))
import context_hook
import delegate
import harness_eval
import memory_compile
import memory_query
import memory_store
import route_task


class RoutingTest(unittest.TestCase):
    def test_router_keeps_decisions_with_claude_and_uses_outcomes(self):
        self.assertEqual(route_task.infer_kind("Revisar y corregir el endpoint"), "implementation")
        self.assertEqual(route_task.infer_kind("Crear tests del endpoint"), "tests")
        yes = route_task.propose("Implementar endpoint", kind="implementation", validation="npm test", history=[])
        self.assertEqual(yes["proposed_agent"], "codex")
        self.assertEqual(yes["decision_owner"], "claude")
        self.assertEqual(route_task.propose("Implementar endpoint", kind="implementation", history=[])['proposed_agent'],
                         "claude")
        self.assertEqual(route_task.propose("Deploy a prod", kind="mechanical", validation="test", history=[])['proposed_agent'],
                         "claude")
        history = [{"kind": "implementation", "repo": "repo-a", "verdict": v} for v in
                   ("accepted", "accepted", "reworked", "reworked", "rejected")]
        cautious = route_task.propose("Implementar endpoint", "repo-a", "implementation", validation="npm test",
                                      history=history)
        self.assertIn("historial_con_retrabajo", cautious["reasons"])
        self.assertEqual(cautious["proposed_agent"], "claude")
        visual = route_task.propose("Ajustar tema oscuro", kind="implementation", validation="npm run build", history=[])
        self.assertIn("comparacion_visual", visual["required_checks"])

    def test_record_stores_hash_not_task_text(self):
        with tempfile.TemporaryDirectory() as d:
            mem = Path(d) / "memory"
            mem.mkdir()
            with mock.patch.object(memory_store, "MEM", str(mem)), mock.patch.object(memory_store, "LOCK", str(mem / ".lock")):
                proposal = route_task.propose("Implementar detalle privado", kind="implementation",
                                              validation="npm test", history=[])
                rid = route_task.record(proposal, "Implementar detalle privado", "projects/repo-a")
                raw = (mem / "routing" / "proposals.json").read_text()
                self.assertNotIn("detalle privado", raw)
                self.assertIn(rid, raw)
                self.assertIn('"repo": "repo-a"', raw)
                with self.assertRaises(SystemExit):
                    route_task.decide(rid, "claude")
                choice = route_task.decide(rid, "claude", "Necesita decisión de arquitectura")
                self.assertEqual(choice["chosen_agent"], "claude")
                with contextlib.redirect_stdout(io.StringIO()):
                    summary = harness_eval.routing_outcomes()
                self.assertEqual(summary["overrides"], 1)


class TaskMemoryTest(unittest.TestCase):
    def test_prompt_reranks_scoped_memory_and_feedback_is_cautious(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            mem = root / "memory"
            compiled = mem / "compiled"
            compiled.mkdir(parents=True)
            (root / "projects" / "repo-a" / ".git").mkdir(parents=True)
            rules = {"rules": [
                {"id": "T-1-r1", "rule": "Revisar cache al cambiar sesiones", "tags": ["repo-a"],
                 "status": "active", "confidence": 0.8, "source": "retrospective"},
                {"id": "T-2-r1", "rule": "Revisar base de datos al cambiar tablas", "tags": ["repo-a"],
                 "status": "active", "confidence": 0.8, "source": "retrospective"},
                {"id": "T-3-r1", "rule": "Revisar zebra al cambiar rutas", "tags": ["repo-a"],
                 "status": "active", "confidence": 0.8, "source": "retrospective"},
            ]}
            (mem / "global_rules.json").write_text(json.dumps(rules))
            (mem / "evidence").mkdir()
            (mem / "evidence" / "rule_stats.json").write_text(json.dumps({"T-2-r1": {
                "sessions_injected": [str(i) for i in range(5)], "violations": ["a", "b"]}}))
            patches = [mock.patch.object(memory_store, "MEM", str(mem)),
                       mock.patch.object(memory_store, "ROOT", str(root)),
                       mock.patch.object(memory_query, "ROOT", str(root)),
                       mock.patch.object(memory_compile, "OUT", str(compiled))]
            with contextlib.ExitStack() as stack:
                for patch in patches:
                    stack.enter_context(patch)
                static, _ = memory_compile.render_scope("repo", "repo-a")
                (compiled / "repo-repo-a.md").write_text(static)
                sid = f"intelligence-{os.getpid()}-{id(self)}"
                try:
                    digest = context_hook.digests_for("repo-a zebra rutas", sid,
                                                      task_text="repo-a zebra rutas")
                    self.assertLess(static.index("T-1-r1"), static.index("T-3-r1"))
                    self.assertLess(digest.index("T-3-r1"), digest.index("T-1-r1"))
                    ranked = memory_query.rank(memory_query.build_ctx(repos=["repo-a"], universal=False))
                    penalized = next(x for x in ranked if x["entry"]["id"] == "T-2-r1")
                    self.assertEqual(penalized["feedback"]["adjustment"], -0.08)
                    self.assertIn("correcciones similares 2/5", memory_query.entry_line(penalized))
                finally:
                    context_hook.reset_state(sid)


class HistoricalEvalTest(unittest.TestCase):
    def test_human_label_survives_rebuild_and_eval_is_leave_one_out(self):
        with tempfile.TemporaryDirectory() as d:
            mem = Path(d) / "memory"
            for rid, title, verdict, command in (
                ("d-1", "Review PR bugs", "accepted", ""),
                ("d-2", "Implementar endpoint", "reworked", "npm test"),
            ):
                folder = mem / "delegations" / rid
                folder.mkdir(parents=True)
                (folder / "meta.json").write_text(json.dumps({"title": title, "mode": "read" if rid == "d-1" else "write",
                                                               "task_kind": "other", "verdict": {"value": verdict}}))
                (folder / "result-1.json").write_text(json.dumps({"validation": {"command": command}}))
            with mock.patch.object(memory_store, "MEM", str(mem)), mock.patch.object(memory_store, "LOCK", str(mem / ".lock")):
                with contextlib.redirect_stdout(io.StringIO()):
                    harness_eval.build()
                    harness_eval.label("d-2", "codex", "La validación se puede reforzar")
                    harness_eval.build()
                    results = harness_eval.evaluate()
                dataset = json.loads((mem / "evals" / "routing_cases.json").read_text())
                second = next(c for c in dataset["cases"] if c["id"] == "d-2")
                self.assertEqual(second["label_quality"], "human")
                self.assertEqual(len(results), 2)
                self.assertTrue(all(r["match"] for r in results))


class HandoffFindingsTest(unittest.TestCase):
    def test_findings_have_evidence_and_are_reported(self):
        self.assertIn("findings", delegate.SCHEMA["properties"])
        self.assertIn("findings", delegate.SCHEMA["required"])
        result = {"summary": "Revisión completa", "validation": {}, "open_questions": [],
                  "findings": [{"file": "src/api.py", "line": 12, "claim": "Falta validar el token",
                                "evidence": "La función acepta cualquier cadena", "confidence": 0.9}]}
        meta = {"id": "demo", "agent": "codex", "status": "done", "dir": "/tmp", "diffstat": "sin cambios",
                "usage_schema": 2, "usage": {"input": 0, "cached_input": 0, "output": 0}}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            delegate.report(meta, result)
        self.assertIn("src/api.py:12", out.getvalue())
        self.assertIn("Falta validar el token", out.getvalue())


if __name__ == "__main__":
    unittest.main()
