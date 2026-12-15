"""Tests del hook de autonomía y del detector de correcciones, con mensajes reales (anonimizados) de la
auditoría de sesiones del 2026-12-04.

Run: python3 -m unittest discover -s tests -v
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
sys.path.insert(0, SCRIPTS)
import correction_miner as cm  # noqa: E402


def hook(mode, payload, tmp):
    env = dict(os.environ, TMPDIR=tmp)
    r = subprocess.run([sys.executable, os.path.join(SCRIPTS, "autonomy_hook.py"), mode],
                       input=json.dumps(payload), capture_output=True, text=True, env=env, timeout=10)
    return r.stdout.strip()


def transcript(tmp, text):
    p = os.path.join(tmp, "t.jsonl")
    with open(p, "w") as f:
        f.write(json.dumps({"type": "user", "message": {"content": "avanza"}}) + "\n")
        f.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}) + "\n")
    return p


class AutonomyHook(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def prompt(self, text, sid="s1"):
        return hook("prompt", {"session_id": sid, "prompt": text}, self.tmp)

    def stop(self, text, sid="s1", active=False):
        out = hook("stop", {"session_id": sid, "transcript_path": transcript(self.tmp, text),
                            "stop_hook_active": active}, self.tmp)
        return json.loads(out) if out else None

    def test_no_grant_no_output(self):
        self.assertEqual(self.prompt("Avancemos con 777"), "")
        self.assertIsNone(self.stop("Listo el análisis. ¿Hago push y abro el PR?"))

    def test_grant_prod_reminds_and_blocks_permission_question(self):
        self.assertIn("a prod", self.prompt("Avanza con todo hasta deploy"))
        self.assertIn("[autonomía]", self.prompt("ok"))  # sigue vigente en el turno siguiente
        b = self.stop("Tests en verde. ¿Hago push de `feature/msof-789` y abro el PR hacia `develop`?")
        self.assertEqual(b["decision"], "block")

    def test_block_only_once(self):
        self.prompt("no me dejes pendientes")
        self.assertIsNone(self.stop("¿Avanzo con el deploy a dev?", active=True))

    def test_legit_questions_pass(self):
        self.prompt("Corrige todo hasta prod")
        self.assertIsNone(self.stop("¿`contacto@msoftia.com` es la dirección correcta para el botón de reserva?"))
        self.assertIsNone(self.stop("¿Borro las tablas bak762_* de prod?"))
        self.assertIsNone(self.stop("Quedó desplegado y verificado."))

    def test_prod_revoked_keeps_dev(self):
        self.prompt("avanza con todo hasta prod")
        self.assertNotIn("a prod", self.prompt("No en prod aun no. Hasta terminar todo el modulo"))
        self.assertIsNone(self.stop("¿Lo despliego en prod?"))
        self.assertEqual(self.stop("¿Lo despliego en el dev del cliente?")["decision"], "block")

    def test_stop_word_revokes(self):
        self.prompt("avanza con todo")
        self.assertEqual(self.prompt("Pará, eso no era"), "")
        self.assertIsNone(self.stop("¿Avanzo con el merge?"))

    def test_sessions_are_isolated(self):
        self.prompt("avanza con todo", sid="a")
        self.assertIsNone(self.stop("¿Avanzo con el merge?", sid="b"))


class CorrectionRecall(unittest.TestCase):
    REAL = ["No me dejes pendientes", "no quiuero que dejes pendientes", "No veo los cambios en dev",
            "Si, pero recuerda hacerlo siempre", "Si tenes acceso al n8n. Anteriormente vos creaste los workflows",
            "Infoquintas y abbrivo ya no son muestros recuerda y corrige documentación",
            "en la home no veo productos", "El Bot que me alerta de admin abbrivo sigue molestando",
            "Si pero cual es la causa?", "No en prod aun no. Hasta terminar todo el modulo",
            "No olvides hacer build y deployar", "No me gusta la idea. Como que opcion C?"]
    NOT = ["Avanza", "766", "Si", "Avancemos con 777", "Dale un redesign a miplatafacil",
           "Recordame en que estado quedo carballo ps9", "Validemos tickets con los que seguir",
           "Necesito que pongas carballo prod en mantenimiento"]

    def hit(self, t):
        return bool(cm.CORRECTION.search(t) or cm.CORRECTION_ANYWHERE.search(t))

    def test_recall(self):
        self.assertEqual([t for t in self.REAL if not self.hit(t)], [])

    def test_precision(self):
        self.assertEqual([t for t in self.NOT if self.hit(t)], [])


class SessionAudit(unittest.TestCase):
    def test_long_session_counts_only_recent_events(self):
        import datetime
        import session_audit as sa
        tmp = tempfile.mkdtemp()
        p = os.path.join(tmp, "long.jsonl")
        old = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=5)).isoformat()
        now = datetime.datetime.now(datetime.timezone.utc).isoformat()
        rows = [
            {"timestamp": old, "type": "user", "message": {"content": "avanza con todo"}},
            {"timestamp": old, "type": "assistant", "message": {"content": [{"type": "text", "text": "¿Avanzo?"}]}},
            {"timestamp": old, "type": "user", "message": {"content": "sí"}},
            {"timestamp": now, "type": "user", "message": {"content": "pedido nuevo"}},
        ]
        with open(p, "w") as f:
            f.write("\n".join(json.dumps(r) for r in rows))
        sa.transcripts = lambda days, ws=None, worktrees=True: [p]
        sa.known_secrets = lambda: []
        R = sa.audit(2)
        self.assertEqual((R["sessions"], R["user_msgs"], R["bare_yes"], R["autonomy_asks"]),
                         (1, 1, 0, 0))

    def test_counts_pauses_errors_and_commands(self):
        import session_audit as sa
        tmp = tempfile.mkdtemp()
        p = os.path.join(tmp, "s.jsonl")
        rows = [
            {"type": "user", "message": {"content": "avanza con todo hasta prod"}},
            {"type": "assistant", "message": {"content": [
                {"type": "text", "text": "Listo. ¿Hago push y abro el PR?"},
                {"type": "tool_use", "id": "t1", "name": "Bash",
                 "input": {"command": "cd /x && git -c credential.helper= push"}}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "t1", "is_error": True,
                                                       "content": "fatal: could not read Username for 'https://github.com'"}]}},
            {"type": "user", "message": {"content": "Si"}},
            {"type": "user", "message": {"content": "Orca restarted. Resume the original unfinished user task"}},
        ]
        with open(p, "w") as f:
            f.write("\n".join(json.dumps(r) for r in rows))
        sa.transcripts = lambda days, ws=None, worktrees=True: [p]
        sa.known_secrets = lambda: ["could not read Username"]  # sintético: cuenta como fuga
        R = sa.audit(7)
        self.assertEqual(R["leaks"], [(1, os.path.basename(p)[:8])])
        self.assertEqual((R["bare_yes"], R["autonomy_asks"], R["resumes"]), (1, 1, 1))
        self.assertEqual(R["errors"]["git-credenciales"], 1)
        self.assertIn("git -c credential.helper=… (manual)", R["cmd"])
        self.assertIn("Pausas evitables", sa.render(R, 7))

    def test_recurring_noop_runs(self):
        import session_audit as sa
        tmp = tempfile.mkdtemp()
        finals = ["No tomé ningún ticket para desarrollar ni deployé nada.",
                  "No hay ticket para desarrollar en esta corrida.",
                  "No tomé ningún ticket para desarrollar, pero sí instalé uno que estaba listo.",
                  "Tomé MSOF-1 y lo dejé en review."]
        paths = []
        for n, fin in enumerate(finals):
            p = os.path.join(tmp, f"run{n}.jsonl")
            with open(p, "w") as f:
                f.write(json.dumps({"type": "user", "message": {"content": "Identifica los tickets del sprint"}}) + "\n")
                # Una llamada (el pre-chequeo) por corrida: sin llamadas, session_audit la cuenta como sin acción.
                call = {"type": "tool_use", "id": f"t{n}", "name": "Bash", "input": {"command": "python3 scripts/sprint_triage.py"}}
                f.write(json.dumps({"type": "assistant", "message": {"usage": {"cache_read_input_tokens": 1000},
                                                                      "content": [call, {"type": "text", "text": fin}]}}) + "\n")
            paths.append(p)
        sa.transcripts = lambda days, ws=None, worktrees=True: paths
        sa.known_secrets = lambda: []
        R = sa.audit(7)
        (runs,) = R["recurring"].values()
        self.assertEqual([r["noop"] for r in runs], [True, True, False, False])
        self.assertIn("2 sin acción", sa.render(R, 7))


if __name__ == "__main__":
    unittest.main()
