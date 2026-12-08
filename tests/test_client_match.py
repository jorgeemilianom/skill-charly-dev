"""client_match.py, run_precheck (mensaje de cliente) y session_audit (imágenes, corridas baratas)."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import client_match  # noqa: E402
import session_audit  # noqa: E402

MSG = ("Buenos dias @Jorge, estoy revisando y no se ha ejecutado las tareas cron despues del 3 de Diciembre, "
       "mira a ver porque pueda estar pasando o generar un aviso al mail. Gracias")


def fake_ws():
    d = tempfile.mkdtemp()
    for name, body in {
        "SoftControl": "Tienda PrestaShop en España. Contacto: Emilio. Crons de importación dropshipping.",
        "Carballo": "Sync SAP → PrestaShop. Categorías y stock. Cron cada hora.",
        "QuintaApp": "Ex-cliente. Crons de reservas.",
        "_infra": "cron cron cron",
    }.items():
        os.makedirs(os.path.join(d, "Business", name))
        open(os.path.join(d, "Business", name, "context.md"), "w").write(body)
    return d


class ClientMatch(unittest.TestCase):
    def test_spain_cron_message_prefers_softcontrol(self):
        clients = client_match.load_clients(fake_ws(), include_ex=False)
        self.assertNotIn("QuintaApp", clients)
        self.assertNotIn("_infra", clients)
        self.assertEqual(client_match.rank(MSG, clients)[0][1], "SoftControl")

    def test_named_client_is_clear(self):
        ws = fake_ws()
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts/client_match.py"), "--workspace", ws,
                            "--text", "falló el sync de categorías de Carballo"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("probable: Carballo", r.stdout)


class Precheck(unittest.TestCase):
    def test_client_message_prompt_triggers_match(self):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts/run_precheck.py")],
                           input=json.dumps({"prompt": "Tengo nuevo mensaje de cliente:\n" + MSG}),
                           capture_output=True, text=True)
        self.assertIn("client_match.py", r.stdout)

    def test_unrelated_prompt_is_silent(self):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "scripts/run_precheck.py")],
                           input=json.dumps({"prompt": "hola"}), capture_output=True, text=True)
        self.assertEqual(r.stdout.strip(), "")


class AuditImages(unittest.TestCase):
    def test_image_results_not_counted_as_chars(self):
        txt, n = session_audit.result_body({"content": [{"type": "image", "source": {"data": "A" * 300000}},
                                                        {"type": "text", "text": "ok"}]})
        self.assertEqual((txt, n), ("ok", 1))


if __name__ == "__main__":
    unittest.main()
