"""The context warning must become available again after a compact/clear."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "scripts"))
import context_guard
import session_context


class ContextGuardTest(unittest.TestCase):
    def test_session_reset_clears_guard_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            guard = Path(directory) / "session.guard.json"
            guard.write_text(json.dumps([70000, 110000]))
            with mock.patch.object(context_guard, "state_path", return_value=str(guard)), \
                 mock.patch("context_hook.reset_state"), \
                 mock.patch("memory_store.backup"):
                session_context.side_effects({"source": "compact", "session_id": "session"})
            self.assertFalse(guard.exists())

    def test_default_thresholds_precede_auto_compact(self):
        settings = Path(__file__).resolve().parents[1] / ".claude" / "settings.json"
        compact_at = int(json.loads(settings.read_text())["env"]["CLAUDE_CODE_AUTO_COMPACT_WINDOW"])
        self.assertEqual(context_guard.STEPS, [120000, 180000, 250000])
        self.assertLessEqual(context_guard.STEPS[-1], compact_at)


if __name__ == "__main__":
    unittest.main()
