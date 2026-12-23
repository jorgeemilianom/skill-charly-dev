"""Tests de scripts/access.py (parser de credentials.md, merge, redact) y de la clasificación de
scripts/sprint_triage.py, con datos sintéticos que imitan los formatos reales de Business/.

Run: python3 -m unittest discover -s tests -v
"""
import os
import sys
import tempfile
import unittest

SCRIPTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scripts")
sys.path.insert(0, SCRIPTS)
import access  # noqa: E402
import secret_guard as sg  # noqa: E402
import sprint_triage as st  # noqa: E402

CREDS = """# Credenciales — Cliente X

## Infra

ssh root@10.0.0.5
)Ab3?Xy(Z2@qWe

## Datos Prod
ssh soft@10.0.0.6
Contraseña: Sup3rSecreta.

## Datos Dev
IP: 10.0.0.7
Usuario: UPWORK
Contraseña: Otra.Clave!9

token: required
api_key: `sk-abc123def456`
"""
AGENT = """# Agent.md
## 4. Acceso
- Host: `10.0.0.7`
- Puerto: `2222`
- Usuario: `UPWORK`
- Contraseña: variable de entorno `SOFT_SSH_PASSWORD`
"""


class AccessParser(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        d = os.path.join(self.tmp, "Business", "ClienteX")
        os.makedirs(d)
        open(os.path.join(d, "credentials.md"), "w").write(CREDS)
        open(os.path.join(d, "Agent.md"), "w").write(AGENT)
        self._ws, access.WS, access._SECRETS = access.WS, self.tmp, None
        self._cfg = access.ssh_config_entries
        access.ssh_config_entries = lambda: []

    def tearDown(self):
        access.WS, access._SECRETS, access.ssh_config_entries = self._ws, None, self._cfg

    def test_formats_and_merge(self):
        entries, secrets = access.load()
        by = {e["host"]: e for e in entries}
        self.assertEqual(by["10.0.0.5"]["secret"], ")Ab3?Xy(Z2@qWe")  # línea suelta tras `ssh`, con @
        self.assertEqual(by["10.0.0.6"]["secret"], "Sup3rSecreta.")   # etiquetada, punto ambiguo
        dev = by["10.0.0.7"]
        self.assertEqual((dev["user"], dev["secret"], dev["port"]), ("UPWORK", "Otra.Clave!9", 2222))
        self.assertEqual(len([e for e in entries if e["host"] == "10.0.0.7"]), 1)  # merge con Agent.md
        self.assertIn("sk-abc123def456", secrets)
        self.assertNotIn("required", secrets)                                    # palabra, no secreto
        self.assertFalse(any("variable" in s for s in secrets))                  # prosa, no secreto

    def test_describe_and_redact_never_show_secret(self):
        entries, _ = access.load()
        out = "\n".join(access.describe(e) for e in entries)
        for s in (")Ab3?Xy(Z2@qWe", "Sup3rSecreta.", "Otra.Clave!9"):
            self.assertNotIn(s, out)
        red = access.redact_text("pw=)Ab3?Xy(Z2@qWe y Sup3rSecreta. ok")
        self.assertNotIn("Ab3?Xy", red)
        self.assertNotIn("Sup3rSecreta", red)

    def test_match(self):
        entries, _ = access.load()
        hits = [e["host"] for e in entries if access.matches(e, "clientex dev")]
        self.assertEqual(hits, ["10.0.0.7"])


def issue(key, cat="todo", desc="", comments=(), changelog=(), state="To Do"):
    return {"issue_key": key, "summary": key, "state_category": cat, "state_name": state, "description": desc,
            "comments": [dict(visibility="internal", **c) for c in comments], "changelog": list(changelog)}


class Triage(unittest.TestCase):
    def test_blocked_until_user_acts(self):
        nc = {"created_at": "2026-12-04 21:03", "body": "No se tomó para desarrollo: falta contexto."}
        R = st.classify([issue("A", comments=[nc])], [])
        self.assertEqual([x["key"] for x in R["blocked"]], ["A"])
        upd = {"created_at": "2026-12-05 09:00", "author_name": "Jorge", "field": "description"}
        R = st.classify([issue("A", comments=[nc], changelog=[upd])], [])
        self.assertEqual([x["key"] for x in R["needs_context"]], ["A"])

    def test_long_description_blocked_by_no_context_comment(self):
        """MSOF-865: descripción larga + comentario interno de falta de contexto vigente → bloqueado."""
        nc = {"created_at": "2026-12-17 05:01", "body": "Revisión del sprint activo: falta contexto para iniciar."}
        own = {"created_at": "2026-12-17 06:00", "body": "Nota interna del agente sin autor."}
        moved = {"created_at": "2026-12-21 12:50", "author_name": "Jorge", "field": "sprint_id"}
        R = st.classify([issue("L", desc="x" * 500, comments=[nc, own], changelog=[moved])], [])
        self.assertEqual([x["key"] for x in R["blocked"]], ["L"])
        self.assertEqual(R["candidates"], [])

    def test_human_comment_after_unblocks_long_description(self):
        nc = {"created_at": "2026-12-17 05:01", "body": "Falta contexto para tomar el ticket."}
        reply = {"created_at": "2026-12-17 08:00", "author_name": "Jorge", "body": "Definido: hacer X."}
        R = st.classify([issue("L", desc="x" * 500, comments=[nc, reply])], [])
        self.assertEqual([x["key"] for x in R["candidates"]], ["L"])
        R = st.classify([issue("S", comments=[nc, reply])], [])
        self.assertEqual([x["key"] for x in R["needs_context"]], ["S"])

    def test_blocked_only_is_not_actionable_and_unchanged(self):
        """Sin cambios accionables sale con 3 y marca «sin cambios» para no repetir comentarios."""
        import contextlib
        import io
        nc = {"created_at": "2026-12-17 05:01", "body": "Falta contexto."}
        full = issue("MSOF-1", desc="x" * 500, comments=[nc])
        full.update(updated_at="2026-12-17 05:01", priority="medium")
        calls = {"sprints": [{"name": "s", "start_date": "2026-12-01", "end_date": "2099-01-01"}],
                 "search": {"issues": [full]}, "get": full}
        old_pm, old_state, old_argv = st.pm, st.STATE, sys.argv
        st.pm = lambda *a: calls[a[0]]
        st.STATE = os.path.join(tempfile.mkdtemp(), "last.json")
        try:
            sys.argv = ["x"]
            outs = []
            for _ in range(2):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(st.main(), 3)
                outs.append(out.getvalue())
            self.assertIn("bloqueado  MSOF-1", outs[0])
            self.assertNotIn("TOMAR", outs[0])
            self.assertIn("sin cambios desde", outs[1])
        finally:
            st.pm, st.STATE, sys.argv = old_pm, old_state, old_argv

    def test_candidate_and_deploy(self):
        R = st.classify([issue("B", desc="x" * 60)], [])
        self.assertEqual([x["key"] for x in R["candidates"]], ["B"])
        hint = {"created_at": "2026-12-04 23:05", "body": "**Avance** — listo para instalar en el dev del cliente."}
        done = {"created_at": "2026-12-05 03:03", "body": "**Instalado en el dev del cliente (2026-12-05)**"}
        ok = {"created_at": "2026-12-05 10:00", "body": "Se puede deployar a prod."}
        R = st.classify([], [issue("C", "in_progress", comments=[hint])])
        self.assertEqual([x["key"] for x in R["deploy_hint"]], ["C"])
        self.assertEqual(R["deploy_ok"], [])
        R = st.classify([], [issue("C", "in_progress", comments=[hint, done])])
        self.assertEqual(R["deploy_hint"], [])
        R = st.classify([], [issue("D", "in_progress", comments=[ok])])
        self.assertEqual([x["key"] for x in R["deploy_ok"]], ["D"])

    def test_no_active_sprint_exits_3_without_keyerror(self):
        """MSOF-869: con el siguiente sprint en `planned`, search devuelve {"total": 0} sin `issues`."""
        import contextlib
        import io
        calls = {"sprints": [], "search": {"total": 0}}
        old_pm, old_state = st.pm, st.STATE
        st.pm = lambda *a: calls[a[0]]
        st.STATE = os.path.join(tempfile.mkdtemp(), "last.json")
        old_argv = sys.argv
        try:
            self.assertEqual(st.issues_of({"total": 0}), [])
            for argv in (["x", "--no-save"], ["x", "--json"]):
                sys.argv = argv
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(st.main(), 3)
                self.assertIn("SIN SPRINT ACTIVO" if "--json" not in argv else '"no_active_sprint": true',
                              out.getvalue())
            sys.argv = ["x"]
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(st.main(), 3)
            self.assertIn("sin cambios desde", out.getvalue())
        finally:
            st.pm, st.STATE, sys.argv = old_pm, old_state, old_argv


class SecretGuard(unittest.TestCase):
    def test_blocks_raw_reads(self):
        deny = ["cat Business/iBender/credentials.md",
                "cd /var/www/msoftia && grep -n -i -A4 'ssh' Business/iBender/credentials.md | sed -E 's/(pass:).*/\\1 ***/I'",
                "sed -n '26p' Business/iBender/credentials.md",
                "head -40 Business/X/credentials.md; ls",
                "cd Business/SoftControl && sed -E 's/(pass)[^\\n]*/\\1: <r>/I' credentials.md | head -60"]
        for c in deny:
            self.assertTrue(sg.verdict("Bash", {"command": c}), c)
        self.assertTrue(sg.verdict("Read", {"file_path": "/w/Business/X/credentials.md"}))

    def test_allows_safe_uses(self):
        ok = ["grep -l 72.60.60.75 Business/*/credentials.md",
              "cat Business/X/credentials.md | python3 scripts/access.py redact",
              "python3 scripts/access.py find ibender",
              "ls Business/X && test -f Business/X/credentials.md",
              "git status --short", "cat Business/X/context.md",
              'grep -rn "credentials.md" skills agent-context.md | cut -c1-200',
              "sed -i 's/credentials.md/access.py/' skills/x/SKILL.md"]
        for c in ok:
            self.assertFalse(sg.verdict("Bash", {"command": c}), c)
        self.assertFalse(sg.verdict("Read", {"file_path": "/w/Business/X/context.md"}))

    def test_blocks_other_business_files_with_secrets(self):
        """run-6: las fugas salían de Agent.md / INFRA.md, que también tienen contraseñas."""
        tmp = tempfile.mkdtemp()
        d = os.path.join(tmp, "Business", "Soft")
        os.makedirs(d)
        open(os.path.join(d, "Agent.md"), "w").write("$env:SSH_PASSWORD = 'Zq9!kk.77'\n")
        open(os.path.join(d, "context.md"), "w").write("sin secretos\n")
        old_s, old_root = sg._SECRETS, sg.live_root
        sg._SECRETS, sg.live_root = ["Zq9!kk.77"], lambda: None
        try:
            for c in ["cat Business/Soft/Agent.md | head -150",
                      f"cd {tmp}; grep -n -iE 'ssh|deploy' Business/Soft/Agent.md | grep -v -i pass",
                      f"cd {d} && cat Agent.md"]:
                self.assertTrue(sg.verdict("Bash", {"command": c}, cwd=tmp), c)
            for c in ["cat Business/Soft/context.md",
                      "cat Business/Soft/Agent.md | python3 scripts/access.py redact",
                      "grep -l ssh Business/Soft/Agent.md"]:
                self.assertFalse(sg.verdict("Bash", {"command": c}, cwd=tmp), c)
            self.assertTrue(sg.verdict("Bash", {"command":
                "head -40 Business/Soft/*.md 2>/dev/null"}, cwd=tmp))
            self.assertTrue(sg.verdict("Read", {"file_path": os.path.join(d, "Agent.md")}))
            self.assertFalse(sg.verdict("Read", {"file_path": os.path.join(d, "context.md")}))
        finally:
            sg._SECRETS, sg.live_root = old_s, old_root


if __name__ == "__main__":
    unittest.main()
