"""Aprendizaje run-4 (2026-12-07): corridas en worktree con datos del workspace vivo, settings.json sin
claves duplicadas, pre-chequeo inyectado por hook, recordatorio de `delegate.py ask` y notify --to.

Run: python3 -m unittest discover -s tests -v
"""
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

WS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPTS = os.path.join(WS, "scripts")
sys.path.insert(0, SCRIPTS)
import notify  # noqa: E402
import projects  # noqa: E402
import masajes_today  # noqa: E402
import read_nudge  # noqa: E402
import run_precheck  # noqa: E402


def _no_dupes(pairs):
    keys = [k for k, _ in pairs]
    dup = {k for k in keys if keys.count(k) > 1}
    if dup:
        raise AssertionError(f"claves duplicadas en settings.json: {sorted(dup)} (JSON se queda con la última)")
    return dict(pairs)


class SettingsTest(unittest.TestCase):
    def test_no_duplicate_keys_and_hooks_exist(self):
        # 2026-12-07: el merge de skills vendorizadas dejó dos "Stop" y anuló autonomy_hook.py stop sin aviso.
        with open(os.path.join(WS, ".claude", "settings.json"), encoding="utf-8") as f:
            settings = json.load(f, object_pairs_hook=_no_dupes)
        stop_cmds = [h["command"] for blk in settings["hooks"]["Stop"] for h in blk["hooks"]]
        self.assertTrue(any("autonomy_hook.py" in c for c in stop_cmds))
        for blocks in settings["hooks"].values():
            for blk in blocks:
                for h in blk["hooks"]:
                    m = re.search(r"\$CLAUDE_PROJECT_DIR/(scripts/[\w./-]+\.py)", h["command"])
                    if m:
                        self.assertTrue(os.path.isfile(os.path.join(WS, m.group(1))), m.group(1))


class LiveWorkspaceTest(unittest.TestCase):
    def test_memory_root_resolves_to_main_checkout_from_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            main, wt = os.path.join(tmp, "main"), os.path.join(tmp, "wt")
            git = ["git", "-c", "user.email=t@t", "-c", "user.name=t"]
            subprocess.run(git + ["init", "-q", main], check=True)
            open(os.path.join(main, "config.sh"), "w").write("PROJECT_KEY=X\n")
            open(os.path.join(main, "README"), "w").write("x\n")
            subprocess.run(git + ["-C", main, "add", "README"], check=True)
            subprocess.run(git + ["-C", main, "commit", "-qm", "init"], check=True)
            subprocess.run(git + ["-C", main, "worktree", "add", "-q", wt], check=True)
            env = {k: v for k, v in os.environ.items() if k != "MSOFTIA_WS"}
            env["CLAUDE_PROJECT_DIR"] = wt
            out = subprocess.run([sys.executable, "-c", "import memory_store as m; print(m.ROOT)"], cwd=SCRIPTS,
                                 env=env, capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(os.path.realpath(main), os.path.realpath(out))


class PrecheckTest(unittest.TestCase):
    def test_matching_prompt_injects_result_and_advice(self):
        fake = [(re.compile(r"sprint activo", re.I), [sys.executable, "-c", "print('NADA ACCIONABLE'); raise SystemExit(3)"],
                 {3: "Cerrá en este turno."})]
        with patch.object(run_precheck, "PRECHECKS", fake):
            ctx = run_precheck.run("Identifica los tickets en sprint activo")
            self.assertIn("exit 3", ctx)
            self.assertIn("NADA ACCIONABLE", ctx)
            self.assertIn("Cerrá en este turno.", ctx)
            self.assertIsNone(run_precheck.run("otra cosa"))

    def test_real_table_matches_scheduled_prompt(self):
        prompt = "Identifica los tickets en sprint activo, aquellos que esten “por hacer” y toma uno para desarrollar."
        self.assertTrue(any(rx.search(prompt) for rx, _, _ in run_precheck.PRECHECKS))

    def test_learning_prompt_injects_recent_audit(self):
        prompt = "Necesito que analices sesiones recientes y generes aprendizaje que mejore el harness."
        ctx = run_precheck.run(prompt)
        self.assertIn("`session_audit.py` ya corrió (exit 0)", ctx)
        self.assertIn("Auditoría de sesiones", ctx)

    def test_scheduled_masajes_prompt_matches(self):
        prompt = ("quiero que ingreses a backoffice, en business MasajesEnSantaFe valides los turnos "
                  "que hay hoy asignados y me mandes un reporte por whatsapp")
        self.assertTrue(run_precheck.PRECHECKS[0][0].search(prompt))
        self.assertIn("--prepare", run_precheck.PRECHECKS[0][1])
        self.assertIn("--message-file", run_precheck.PRECHECKS[0][2][0])


class MasajesTodayTest(unittest.TestCase):
    def test_report_counts_appointments_and_blocks(self):
        day = __import__("datetime").date(2026, 12, 18)
        events = [
            {"type": "block", "status": "confirmed", "start_time": "2026-12-18 09:00:00",
             "end_time": "2026-12-18 17:00:00", "title": "MELI"},
            {"type": "appointment", "status": "confirmed", "start_time": "2026-12-18 18:00:00",
             "end_time": "2026-12-18 19:00:00", "client": {"name": "Ana"}},
        ]
        text = masajes_today.report(day, events)
        self.assertIn("Turnos confirmados: 1", text)
        self.assertIn("18:00–19:00 · Ana", text)
        self.assertIn("Bloqueos: 1", text)
        self.assertIn("09:00–17:00 · MELI", text)

    def test_limit_rejects_incomplete_report(self):
        day = __import__("datetime").date(2026, 12, 18)
        with self.assertRaisesRegex(ValueError, "incompleto"):
            masajes_today.report(day, [{"type": "block"}] * 100)

    def test_prepare_creates_private_file_with_exact_report(self):
        path = masajes_today.prepare("Agenda Masajes — prueba")
        try:
            with open(path, encoding="utf-8") as saved:
                self.assertEqual(saved.read(), "Agenda Masajes — prueba\n")
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        finally:
            os.unlink(path)


class ReadNudgeTest(unittest.TestCase):
    def ev(self, size, tool="Read", path="/p/a.php", cmd=None):
        inp = {"command": cmd} if cmd else {"file_path": path}
        return {"tool_name": tool, "tool_input": inp, "tool_response": "x" * size}

    def test_nudges_once_after_threshold(self):
        st = {}
        self.assertIsNone(read_nudge.step(self.ev(30000), st))
        self.assertIn("delegate.py ask", read_nudge.step(self.ev(15000, "Bash", cmd="cat src/A.tsx"), st))
        self.assertIsNone(read_nudge.step(self.ev(90000), st))

    def test_ask_or_non_source_never_nudges(self):
        st = {}
        read_nudge.step({"tool_name": "Bash", "tool_input": {"command": "python3 scripts/delegate.py ask 'x'"}}, st)
        self.assertIsNone(read_nudge.step(self.ev(90000), st))
        self.assertIsNone(read_nudge.step(self.ev(90000, path="/p/notes.md"), {}))

    def test_large_bash_output_nudges_once_even_when_not_code(self):
        st = {}
        first = read_nudge.step(self.ev(25000, "Bash", cmd="python3 scripts/projects.py get MSOF-1"), st)
        self.assertIn("--brief", first)
        self.assertIsNone(read_nudge.step(self.ev(25000, "Bash", cmd="python3 scripts/projects.py get MSOF-2"), st))


class NotifyToTest(unittest.TestCase):
    def test_to_overrides_phone_and_skips_group(self):
        env = {"HARNESS_NOTIFY_MODE": "evolution-direct", "HARNESS_NOTIFY_PHONE": "5490000000000",
               "HARNESS_NOTIFY_GROUP_JID": "1@g.us", "HARNESS_NOTIFY_GROUP_SUBJECT": "g",
               "HARNESS_NOTIFY_EVO_URL": "https://e.test", "HARNESS_NOTIFY_EVO_INSTANCE": "i",
               "HARNESS_NOTIFY_EVO_KEY_FILE": "/nonexistent"}
        buf = io.StringIO()
        with redirect_stdout(buf):
            self.assertEqual(0, notify.send_payload({"message": "hola"}, env, dry_run=True, to="+54 9 342 111-2222"))
        self.assertIn("destino: número 5493421112222", buf.getvalue())
        with self.assertRaises(ValueError):
            notify.send_payload({"message": "hola"}, {"HARNESS_NOTIFY_WEBHOOK": "https://w"}, dry_run=True, to="5493421112222")


class ProjectsCliTest(unittest.TestCase):
    def test_get_accepts_several_keys_and_json(self):
        a = projects.build_parser().parse_args(["get", "MSOF-1", "MSOF-2", "--json"])
        self.assertEqual(["MSOF-1", "MSOF-2"], a.key)


if __name__ == "__main__":
    unittest.main()
