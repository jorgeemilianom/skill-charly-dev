"""Token reporting counts each API response once and keeps transcript content private."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(__file__)), "scripts"))
import token_report


class TokenReportTest(unittest.TestCase):
    def test_deduplicates_messages_and_counts_context(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "session.jsonl"
            response = {"type": "assistant", "timestamp": "2026-11-20T21:00:00Z",
                        "message": {"id": "msg-1", "content": "private conversation",
                                    "usage": {"input_tokens": 10, "cache_creation_input_tokens": 20,
                                              "cache_read_input_tokens": 30, "output_tokens": 5}}}
            user = {"type": "user", "timestamp": "2026-11-20T20:59:00Z",
                    "message": {"content": "Trabajar MSOF-777 con datos privados"}}
            response["message"]["model"] = "claude-example"
            response["message"]["usage"]["output_tokens_details"] = {"thinking_tokens": 3}
            path.write_text(json.dumps(user) + "\n" + json.dumps(response) + "\n" + json.dumps(response) + "\n")
            result = token_report.session(path)
            summary = token_report.summarize([result])
            self.assertEqual(summary["requests"], 1)
            self.assertEqual(summary["total_tokens"], 65)
            self.assertEqual(summary["median_context_tokens"], 60)
            self.assertEqual(summary["thinking_tokens"], 3)
            self.assertEqual(summary["models"]["claude-example"]["output_tokens"], 5)
            self.assertEqual(result["ticket_chunks"]["MSOF-777"]["totals"]["output_tokens"], 5)
            self.assertNotIn("private conversation", str(result))

    def test_timestamp_boundary(self):
        cutoff = token_report.utc_time("2026-11-20T21:48:12Z")
        self.assertLess(token_report.utc_time("2026-11-20T21:00:00Z"), cutoff)
        self.assertGreater(token_report.utc_time("2026-11-20T22:00:00Z"), cutoff)


if __name__ == "__main__":
    unittest.main()
