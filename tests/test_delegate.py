"""Contract tests for the explicit Claude/Codex context handoff."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "scripts"))
import delegate


class ContextHandoffTest(unittest.TestCase):
    def test_prompt_keeps_context_separate_from_task(self):
        prompt = delegate.initial_prompt("read", "Objetivo: revisar el fix", "Decisión: no cambiar la API")
        self.assertLess(prompt.index("--- CONTEXTO DEL DELEGANTE ---"), prompt.index("--- BRIEF ---"))
        self.assertIn("Decisión: no cambiar la API", prompt)
        self.assertIn("Objetivo: revisar el fix", prompt)
        self.assertIn("NO modifiques ningún archivo", prompt)

    def test_context_has_size_limit(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "context.md")
            with open(path, "w") as f:
                f.write("A" * (delegate.MAX_CONTEXT_CHARS + 1))
            with self.assertRaises(SystemExit):
                delegate.read_context(path)


if __name__ == "__main__":
    unittest.main()
