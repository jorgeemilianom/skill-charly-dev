"""Tests de la política de niveles de modelo."""
import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import model_policy as mp  # noqa: E402


class ModelPolicyTest(unittest.TestCase):
    def test_rules(self):
        self.assertEqual(mp.choose_tier("mechanical")[0], "light")
        self.assertEqual(mp.choose_tier("investigation", "read")[0], "light")
        self.assertEqual(mp.choose_tier("review", "read")[0], "standard")
        self.assertEqual(mp.choose_tier("implementation", estimated_minutes=15, has_validation=True)[0], "standard")
        self.assertEqual(mp.choose_tier("implementation", has_validation=False)[0], "heavy")
        self.assertEqual(mp.choose_tier("tests", estimated_minutes=8, has_validation=True)[0], "light")
        self.assertEqual(mp.choose_tier("mechanical", risk="high")[0], "heavy")

    def test_history_escalates(self):
        hist = [{"agent": "codex", "kind": "mechanical", "tier": "light", "verdict": "reworked"}] * 3
        tier, why = mp.choose_tier("mechanical", agent="codex", history=hist)
        self.assertEqual(tier, "standard")
        self.assertIn("retrabajo", why)
        self.assertEqual(mp.choose_tier("mechanical", agent="claude", history=hist)[0], "light")

    def test_override_and_escalate(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"claude": {"light": {"model": "haiku-x"}}}, f)
        os.environ["MODEL_TIERS_FILE"] = f.name
        try:
            self.assertEqual(mp.resolve("claude", "light"), {"model": "haiku-x", "effort": "low"})
            self.assertEqual(mp.resolve("codex", "heavy")["model"], "gpt-6-astra")
        finally:
            del os.environ["MODEL_TIERS_FILE"]
            os.unlink(f.name)
        self.assertEqual(mp.escalate("light"), "standard")
        self.assertEqual(mp.escalate("heavy"), "heavy")


if __name__ == "__main__":
    unittest.main()
