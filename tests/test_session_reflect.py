import importlib.util
import json
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path


SOURCE = Path(__file__).resolve().parents[1] / "scripts/session_reflect.py"
spec = importlib.util.spec_from_file_location("session_reflect", SOURCE)
reflect = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reflect)


class SessionReflectTest(unittest.TestCase):
    def test_naming_only_skips_exact_helper_task(self):
        prompt = ("Name this chat from the user's first request.\n"
                  "First request:\nArreglá el deploy\n"
                  "This is a naming-only task. Do not edit files.")
        self.assertTrue(reflect.naming_only([("user", prompt), ("assistant", "Arreglo del deploy")]))
        self.assertFalse(reflect.naming_only([("user", prompt), ("assistant", "Arreglo del deploy"),
                                              ("user", "Ahora sí arreglalo")]))
        self.assertFalse(reflect.naming_only([("user", "Arreglá el deploy"),
                                              ("assistant", "Ya está")]))

    def test_skips_fragments_without_outcome_and_delegated_read_only_questions(self):
        self.assertTrue(reflect.no_work_outcome([("user", "Investigá el bug")]))
        brief = ("Objetivo: responder esta pregunta sobre el código del directorio actual, sin modificar nada.\n"
                 "Pregunta: ¿Dónde se calcula el precio?")
        self.assertTrue(reflect.no_work_outcome([("user", brief), ("assistant", "Está en price.py:42")]))
        self.assertFalse(reflect.no_work_outcome([("user", "Investigá el bug"),
                                                  ("assistant", "Encontré la causa")]))
        self.assertFalse(reflect.no_work_outcome([("user", brief), ("assistant", "Está en price.py:42"),
                                                  ("user", "Eso no es correcto")]))

    def test_waits_for_assistant_without_losing_user_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            transcript = Path(tmp) / "session.jsonl"
            user = {"type": "user", "message": {"content": "Investigá el bug"}}
            assistant = {"type": "assistant", "message": {"content": [
                {"type": "text", "text": "Encontré la causa"}]}}
            transcript.write_text(json.dumps(user) + "\n")
            with patch.object(reflect.miner, "transcripts", return_value=[("claude", str(transcript))]), \
                 patch.object(reflect.ms, "read_json", return_value={}):
                self.assertEqual([], reflect.session_chunks(quiet_minutes=0, now=time.time() + 1))
                with transcript.open("a") as stream:
                    stream.write(json.dumps(assistant) + "\n")
                chunks = reflect.session_chunks(quiet_minutes=0, now=time.time() + 1)
                self.assertEqual(1, len(chunks))
                self.assertEqual([("user", "Investigá el bug"),
                                  ("assistant", "Encontré la causa")], chunks[0][3])

    def test_sensitive_filter_cannot_leave_user_only_reflection(self):
        self.assertEqual([], reflect.reflect([("user", "Revisá los logs"),
                                               ("assistant", "password=hidden")])["learnings"])

    def test_verifies_literal_evidence_and_user_correction(self):
        events = [("assistant", "El deploy salió bien."),
                  ("user", "No, primero verificá el destino del grupo antes de enviar.")]
        output = {"learnings": [
            {"rule": "Verificar el destino del grupo antes de enviar avisos.", "type": "verify",
             "evidence": "primero verificá el destino del grupo antes de enviar", "confidence": 0.9,
             "explicit_user_correction": True},
            {"rule": "Inventar una causa no observada.", "type": "avoid",
             "evidence": "Esta frase no aparece", "confidence": 0.99,
             "explicit_user_correction": True}]}
        result = reflect.verify_learnings(output, events)
        self.assertEqual(1, len(result))
        self.assertTrue(result[0]["explicit_user_correction"])
        self.assertNotIn("evidence", result[0])

    def test_assistant_quote_cannot_become_user_correction(self):
        events = [("assistant", "Hay que verificar el estado antes de avisar."),
                  ("user", "Listo, gracias.")]
        output = {"learnings": [{"rule": "Verificar el estado antes de avisar.", "type": "verify",
                                 "evidence": "verificar el estado antes de avisar", "confidence": 0.9,
                                 "explicit_user_correction": True}]}
        self.assertFalse(reflect.verify_learnings(output, events)[0]["explicit_user_correction"])

    def test_user_quote_without_correction_cannot_become_rule(self):
        events = [("user", "Necesito verificar el estado antes de avisar.")]
        output = {"learnings": [{"rule": "Verificar el estado antes de avisar.", "type": "verify",
                                 "evidence": "verificar el estado antes de avisar", "confidence": 0.9,
                                 "explicit_user_correction": True}]}
        self.assertFalse(reflect.verify_learnings(output, events)[0]["explicit_user_correction"])

    def test_sensitive_text_not_sent_to_model(self):
        events = [("user", "password=hidden"), ("user", "Revisá los logs del servidor"),
                  ("assistant", "Encontré un error repetido")]
        compact = reflect.compact_events(events)
        self.assertEqual(2, len(compact))
        self.assertNotIn("hidden", str(compact))


if __name__ == "__main__":
    unittest.main()
